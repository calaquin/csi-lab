"""CSI Lab: local, consent-based offline review of Home Assistant experiments."""
import csv
import hashlib
import html
import io
import json
import math
import os
import secrets
import sqlite3
import threading
from collections import defaultdict
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from analysis import (
    EXTENDED_GAP_SECONDS,
    INACTIVE,
    MAX_ALIAS_LENGTH,
    MAX_COMPARE_SESSIONS,
    MAX_SENSORS,
    MIN_COMPARE_SESSIONS,
    MIN_LOCATION_SAMPLES,
    MIN_PAIRED_BINS,
    MIN_REPEAT_VISITS,
    MIN_SENSORS,
    SHORT_VISIT_SECONDS,
    analyze_experiment,
    compare_experiments,
)
from home_assistant import (
    ENV_HA_ALLOW_INSECURE_LAN,
    ENV_HA_CA_FILE,
    ENV_HA_TOKEN_FILE,
    ENV_HA_URL,
    HA_DISCOVERY_MAX_MESSAGE_BYTES,
    HA_MAX_LABEL_LENGTH,
    discover_ha_entities,
    inspect_ha_config,
    is_movement_score_entity,
    is_training_location_entity,
    test_ha_connection,
)
from recording import (
    ACTIVE_RECORDING_STATES,
    MAX_EXPERIMENT_NAME_LENGTH,
    MAX_RECORDING_DURATION_SECONDS,
    MAX_RECORDING_ROWS,
    PENDING_DRAFT_STATES,
    RECORDING_SCHEMA,
    STATE_DISCARDED,
    STATE_IDLE,
    STATE_INTERRUPTED,
    STATE_RECORDING,
    STATE_SAVED,
    STATE_STARTING,
    STATE_STOPPED,
    STATE_STOPPING,
    RecordingError,
    RecordingManager,
)

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 100_000
MAX_TIMELINE_POINTS_PER_SENSOR = 4000
MAX_TIMELINE_TOTAL_POINTS = 16000
MIN_TIMELINE_POINTS_PER_SENSOR = 100
APP_VERSION = '0.2.0'
CSS = '''
:root{color-scheme:light dark;--bg:#f7f8fa;--panel:#fff;--ink:#17202c;--muted:#647184;--line:#dce1e8;--accent:#087f83;--soft:#e8f5f3;--warn-bg:#fef3c7;--warn-ink:#92400e;--warn-line:#f59e0b;--err-bg:#fee2e2;--err-ink:#991b1b;--err-line:#ef4444} @media(prefers-color-scheme:dark){:root{--bg:#10151c;--panel:#19222d;--ink:#e7edf4;--muted:#a1aebe;--line:#344250;--accent:#61d4c5;--soft:#163631;--warn-bg:#2f2209;--warn-ink:#fcd34d;--warn-line:#b45309;--err-bg:#3b1414;--err-ink:#fca5a5;--err-line:#dc2626}}
*{box-sizing:border-box}body{background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,sans-serif;margin:0}main{max-width:1100px;margin:auto;padding:26px 18px 60px}header{display:flex;justify-content:space-between;gap:16px;align-items:center;border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:24px}a{color:var(--accent)}header a{text-decoration:none;font-size:22px;font-weight:800}h1{font-size:clamp(26px,5vw,38px);line-height:1.15;margin:0 0 12px}h2{font-size:19px;margin:0 0 14px}h3{font-size:16px;margin:16px 0 8px}p{margin:8px 0 16px}.muted,small{color:var(--muted)}.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;margin:18px 0}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:20px 0}.metric{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}.metric strong{font-size:26px;display:block;line-height:1.3}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;vertical-align:top;padding:11px 10px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:600;white-space:nowrap}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}code{font-size:12px;overflow-wrap:anywhere}form label{display:block;margin:14px 0 6px;font-weight:600}input[type=text],input[type=file],select{display:block;width:100%;max-width:600px;padding:10px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--ink)}select.inline-select{display:inline-block;width:auto;min-width:180px;padding:7px 10px;font-size:13px}button{border:0;border-radius:8px;padding:11px 16px;font-weight:650;font-size:14px;background:var(--accent);color:var(--bg);cursor:pointer;margin-top:12px}button:disabled{opacity:.45;cursor:not-allowed}.danger{background:transparent;color:#d65b52;border:1px solid #d65b52}.note{background:var(--soft);padding:12px 15px;border-radius:8px}.tag{color:var(--muted);font-size:12px;font-weight:600}.bar{height:5px;background:var(--line);border-radius:9px;min-width:70px;margin-top:6px}.bar i{height:5px;background:var(--accent);display:block;border-radius:9px}.check{font-weight:400!important}footer{font-size:12px;color:var(--muted);margin-top:30px}
.tl-controls{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin:12px 0}.tl-btn-group{display:flex;flex-wrap:wrap;gap:6px}.tl-btn{margin-top:0;padding:7px 12px;font-size:13px;background:var(--bg);color:var(--ink);border:1px solid var(--line)}.tl-btn:hover:not(:disabled){border-color:var(--accent)}.tl-range{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}.tl-legend{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0;max-height:220px;overflow-y:auto;padding-right:2px}.tl-toggle{display:inline-flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);cursor:pointer;font-size:13px;opacity:.62}.tl-toggle.active{opacity:1;border-color:var(--accent)}.tl-toggle input{margin:0;accent-color:var(--accent)}.tl-swatch{width:18px;height:10px;border-radius:3px;flex:0 0 auto;display:inline-block}.tl-toggle-text{display:flex;flex-direction:column;line-height:1.2}.tl-toggle-text strong{font-size:12px}.tl-toggle-text code{font-size:11px;color:var(--muted)}.tl-keys{display:flex;flex-wrap:wrap;gap:10px;margin-left:auto;font-size:12px;color:var(--muted)}.tl-key{display:inline-flex;align-items:center;gap:5px}.tl-key-box{width:14px;height:10px;border-radius:2px;display:inline-block}.tl-key-active{background:rgba(8,127,131,.18);border:1px solid rgba(8,127,131,.65)}.tl-key-open{background:rgba(217,119,6,.18);border:1px dashed rgba(217,119,6,.75)}.tl-key-inactive{background:rgba(100,113,132,.12);border:1px solid var(--line)}.timeline-status{font-size:13px;margin:10px 0}.timeline-status.warn{background:var(--warn-bg);color:var(--warn-ink);border:1px solid var(--warn-line)}.tl-wrap{position:relative;width:100%;margin-top:10px;border-radius:10px;overflow:hidden;border:1px solid var(--line)}#timeline-canvas{display:block;width:100%;cursor:crosshair;touch-action:none}#timeline-canvas.dragging{cursor:grabbing}.tl-tooltip{position:absolute;z-index:5;pointer-events:none;background:var(--panel);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.4;box-shadow:0 6px 20px rgba(0,0,0,.18);max-width:380px;max-height:290px;overflow-y:auto;font-variant-numeric:tabular-nums}.tl-tip-head{font-weight:700;margin-bottom:2px}.tl-tip-label{color:var(--muted);margin-bottom:5px;border-bottom:1px solid var(--line);padding-bottom:4px}.tl-tip-row{display:flex;align-items:center;gap:6px}.tl-tip-dot{width:12px;height:8px;border-radius:2px;flex:0 0 auto;display:inline-block}
.an-toolbar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin:10px 0 14px}.an-toolbar label{display:inline-flex;align-items:center;gap:8px;margin:0;font-size:13px}.an-scale{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}.an-scale-bar{width:110px;height:10px;border-radius:4px;border:1px solid var(--line)}.hm-cell{text-align:right;font-variant-numeric:tabular-nums;border-radius:4px}.hm-missing{color:var(--muted);font-style:italic;background:repeating-linear-gradient(-45deg,transparent,transparent 5px,rgba(128,128,128,.08) 5px,rgba(128,128,128,.08) 10px)}.hm-val{display:block;font-weight:700}.hm-sub{display:block;font-size:11px;opacity:.85}.sensor-hdr{display:inline-flex;align-items:center;gap:6px}.sensor-dot{width:14px;height:9px;border-radius:2px;display:inline-block;flex:0 0 auto}
.corr-cell{text-align:center;font-variant-numeric:tabular-nums;min-width:120px}.corr-unavail{color:var(--muted);font-size:12px}
.diag-list{display:grid;gap:10px;margin:12px 0}.diag-item{border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--bg)}.diag-item.warn{background:var(--warn-bg);color:var(--warn-ink);border-color:var(--warn-line)}.diag-item.err{background:var(--err-bg);color:var(--err-ink);border-color:var(--err-line)}.diag-item.ok{background:var(--soft);border-color:var(--accent)}.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;border:1px solid var(--line);background:var(--panel);color:var(--ink);margin-right:6px}.badge.warn{background:var(--warn-bg);color:var(--warn-ink);border-color:var(--warn-line)}.badge.err{background:var(--err-bg);color:var(--err-ink);border-color:var(--err-line)}.badge.ok{background:var(--soft);color:var(--accent);border-color:var(--accent)}
.alias-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin-top:8px}.alias-field label{margin:0 0 4px;font-size:13px}.alias-field input[type=text]{max-width:none}
.visit-group{border:1px solid var(--line);border-radius:10px;padding:14px;margin:12px 0;background:var(--bg)}.visit-group-hdr{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}.visit-details{margin-top:8px}.visit-details summary{cursor:pointer;font-size:13px;font-weight:600;color:var(--accent)}
.hdr-left{display:flex;flex-wrap:wrap;align-items:center;gap:18px}.top-nav{display:flex;flex-wrap:wrap;gap:6px}.top-nav a{font-size:14px;font-weight:600;padding:6px 11px;border-radius:8px;color:var(--ink);text-decoration:none;border:1px solid transparent}.top-nav a:hover{border-color:var(--line)}.top-nav a[aria-current="page"]{background:var(--soft);color:var(--accent);border-color:var(--accent)}
.tablist{display:flex;flex-wrap:wrap;gap:6px;border-bottom:1px solid var(--line);padding-bottom:10px;margin:18px 0 4px}.tablist button{margin-top:0;padding:8px 14px;font-size:14px;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:8px}.tablist button[aria-selected="true"]{background:var(--accent);color:var(--bg);border-color:var(--accent)}.tablist button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.cmp-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin:12px 0}.cmp-item{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--bg);cursor:pointer;font-weight:400!important;margin:0!important}.cmp-item input{margin-top:3px;accent-color:var(--accent);flex:0 0 auto}.cmp-item-meta{display:flex;flex-direction:column;gap:2px;font-size:13px}.cmp-item-meta strong{font-size:14px}.section-hdr{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px}.section-hdr h2{margin:0}
.ha-actions{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:12px 0}.ha-actions form{margin:0}.ha-actions button{margin-top:0}
.ha-sensor-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin:12px 0}
.ha-sensor-item{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--bg);cursor:pointer;font-weight:400!important;margin:0!important}
.ha-sensor-item:focus-within{outline:2px solid var(--accent);outline-offset:2px}
.ha-sensor-item input{margin-top:3px;accent-color:var(--accent);flex:0 0 auto}
.ha-sensor-meta{display:flex;flex-direction:column;gap:4px;min-width:0;font-size:13px}
.ha-sensor-meta strong{font-size:14px;overflow-wrap:anywhere}
.ha-opt-list{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.ha-opt-pill{display:inline-block;padding:2px 8px;border-radius:6px;border:1px solid var(--line);background:var(--bg);font-size:12px;overflow-wrap:anywhere}
@media(max-width:640px){header{flex-direction:column;align-items:flex-start}.panel{padding:14px}.tl-btn{padding:8px 11px}.tl-keys{margin-left:0}.tablist button{padding:7px 11px;font-size:13px}.ha-sensor-grid{grid-template-columns:1fr}}
'''


def esc(x):
    return html.escape(str(x), quote=True)


def page(title, body, status=200, scripts='', active_nav=''):
    nav_links = [
        ('experiments', '/', 'Experiments'),
        ('compare', '/compare', 'Compare'),
        ('connections', '/connections', 'Connections'),
        ('record', '/record', 'Record'),
        ('about', '/about', 'About'),
    ]
    nav_html = ''.join(
        f'<a href="{href}"{" aria-current=" + chr(34) + "page" + chr(34) if key == active_nav else ""}>{label}</a>'
        for key, href, label in nav_links
    )
    active_banner = ''
    if active_nav != 'record' and recording_manager.is_active_operation():
        rec_st = recording_manager.get_status()
        if rec_st['status'] in ACTIVE_RECORDING_STATES:
            active_banner = (
                f'<div class="diag-item ok" role="status">'
                f'<span class="badge ok">Recording active</span>'
                f'Experimental recording <strong>{esc(rec_st["name"] or "Untitled")}</strong> '
                f'({esc(rec_st["status"])}, {rec_st["sample_count"]:,} measurements) is running independently in the background. '
                f'<a href="/record">Open Record workspace →</a>'
                f'</div>'
            )
    return HTMLResponse(
        f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} | CSI Lab</title><style>{CSS}</style></head><body><main><header><div class="hdr-left"><a href="/">CSI Lab</a><nav class="top-nav" aria-label="Main navigation">{nav_html}</nav></div><span class="tag">v{APP_VERSION} · Offline research</span></header>{active_banner}{body}<footer>Local experiment review · No live tracking · Import only your own or explicitly consented data.</footer></main>{scripts}</body></html>''',
        status_code=status,
    )


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('A timezone is required in every timestamp.')
    return parsed.timestamp()


def fmt_time(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def parse_csv(blob):
    """Accept 1–16 movement score streams and exactly one manual label stream."""
    if not blob or len(blob) > MAX_BYTES:
        raise ValueError('CSV must be between 1 byte and 5 MiB.')
    reader = csv.DictReader(io.StringIO(blob.decode('utf-8-sig')))
    if not {'entity_id', 'state', 'last_changed'}.issubset(reader.fieldnames or []):
        raise ValueError('Expected Home Assistant CSV columns: entity_id, state, last_changed.')
    samples, labels, invalid, ignored = defaultdict(list), defaultdict(list), 0, 0
    for i, row in enumerate(reader, 1):
        if i > MAX_ROWS:
            raise ValueError('The CSV exceeds the 100,000-row limit.')
        entity, state = (row.get('entity_id') or '').strip(), (row.get('state') or '').strip()
        sensor = is_movement_score_entity(entity)
        label = is_training_location_entity(entity)
        if not (sensor or label):
            ignored += 1
            continue
        try:
            t = timestamp(row.get('last_changed') or '')
            if not math.isfinite(t):
                raise ValueError('Invalid timestamp')
            if sensor:
                value = float(state)
                if not math.isfinite(value) or not 0 <= value <= 1:
                    raise ValueError('Invalid score')
                samples[entity].append((t, value))
            else:
                if len(state) > HA_MAX_LABEL_LENGTH:
                    raise ValueError('Invalid label')
                labels[entity].append((t, state))
        except (ValueError, OverflowError):
            invalid += 1
    sensor_count = len(samples)
    label_count = len(labels)
    if sensor_count < MIN_SENSORS:
        raise ValueError(
            f'No eligible Movement Score sensors (sensor.*_movement_score) found. '
            f'Select between {MIN_SENSORS} and {MAX_SENSORS} Movement Score entities and exactly 1 CSI Training Location helper in Home Assistant History.'
        )
    if sensor_count > MAX_SENSORS:
        raise ValueError(
            f'Found {sensor_count} Movement Score sensors; CSI Lab supports between {MIN_SENSORS} and {MAX_SENSORS} sensors per experiment. '
            f'Export a selection with at most {MAX_SENSORS} sensor.*_movement_score entities.'
        )
    if label_count == 0:
        raise ValueError(
            f'No eligible CSI Training Location helper (input_select.*csi_training_location) found. '
            f'Select between {MIN_SENSORS} and {MAX_SENSORS} Movement Score entities and exactly 1 CSI Training Location helper in Home Assistant History.'
        )
    if label_count > 1:
        raise ValueError(
            f'Found {label_count} CSI Training Location helpers; select exactly 1 input_select.*csi_training_location helper in Home Assistant History.'
        )
    ordered_samples = {e: sorted(samples[e], key=lambda p: p[0]) for e in sorted(samples)}
    label_entity, changes = next(iter(labels.items()))
    changes.sort(key=lambda p: p[0])
    # Do not infer an end time for a final active label. Only explicit closed intervals count.
    intervals = [(a[0], b[0], a[1]) for a, b in zip(changes, changes[1:])
                 if a[1].casefold() not in INACTIVE and b[0] > a[0]]
    return ordered_samples, label_entity, changes, intervals, invalid, ignored


SCHEMA = '''
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, imported TEXT NOT NULL, label_entity TEXT NOT NULL, invalid INTEGER NOT NULL, ignored INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS samples(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, entity TEXT NOT NULL, ts REAL NOT NULL, score REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sample_lookup ON samples(session_id, entity, ts);
CREATE TABLE IF NOT EXISTS labels(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, ts REAL NOT NULL, room TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sensor_aliases(entity TEXT PRIMARY KEY, alias TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ha_sensor_config(id INTEGER PRIMARY KEY CHECK (id = 1), schema_version INTEGER NOT NULL, connection_identity TEXT NOT NULL, label_entity TEXT NOT NULL, sensor_entities_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
''' + RECORDING_SCHEMA


def db():
    path = Path(os.getenv('CSI_DB', '/data/csi-lab.sqlite3'))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    if conn.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
        conn.close()
        raise RuntimeError('SQLite foreign key enforcement is required but could not be enabled.')
    conn.executescript(SCHEMA)
    return conn


def delete_experiment(conn, sid):
    """Atomically remove an experiment, its provenance, and any associated HA recording rows."""
    sess = conn.execute('SELECT id, digest FROM sessions WHERE id = ?', (sid,)).fetchone()
    if not sess:
        return False
    meta = conn.execute('SELECT recording_uid FROM session_metadata WHERE session_id = ?', (sid,)).fetchone()
    rec_uids = set()
    if meta and meta['recording_uid']:
        rec_uids.add(meta['recording_uid'])
    if isinstance(sess['digest'], str) and sess['digest'].startswith('ha-recording:'):
        rec_uids.add(sess['digest'].split('ha-recording:', 1)[1])

    rec_ids = {
        r['id']
        for r in conn.execute('SELECT id FROM ha_recordings WHERE finalized_session_id = ?', (sid,)).fetchall()
    }
    for uid in rec_uids:
        for r in conn.execute(
            'SELECT id FROM ha_recordings WHERE recording_uid = ? AND (status = ? OR finalized_session_id = ?)',
            (uid, STATE_SAVED, sid),
        ).fetchall():
            rec_ids.add(r['id'])

    for rid in rec_ids:
        conn.execute('DELETE FROM ha_recording_samples WHERE recording_id = ?', (rid,))
        conn.execute('DELETE FROM ha_recording_labels WHERE recording_id = ?', (rid,))
        conn.execute('DELETE FROM ha_recordings WHERE id = ?', (rid,))

    conn.execute('DELETE FROM samples WHERE session_id = ?', (sid,))
    conn.execute('DELETE FROM labels WHERE session_id = ?', (sid,))
    conn.execute('DELETE FROM session_metadata WHERE session_id = ?', (sid,))
    conn.execute('DELETE FROM sessions WHERE id = ?', (sid,))
    return True


def persist_experiment(
    conn,
    *,
    name,
    digest,
    imported,
    label_entity,
    ordered_samples,
    labels,
    invalid,
    ignored,
    metadata=None,
):
    """Persist an imported or directly recorded experiment atomically into SQLite."""
    sensor_count = len(ordered_samples)
    if sensor_count < MIN_SENSORS or sensor_count > MAX_SENSORS:
        raise ValueError(f'Experiment must contain between {MIN_SENSORS} and {MAX_SENSORS} sensors.')
    if any(not pts for pts in ordered_samples.values()):
        raise ValueError('Every selected sensor must contain at least one measurement.')
    cur = conn.execute(
        'INSERT INTO sessions(name,digest,imported,label_entity,invalid,ignored) VALUES(?,?,?,?,?,?)',
        (name.strip(), digest, imported, label_entity, int(invalid), int(ignored)),
    )
    sid = cur.lastrowid
    conn.executemany(
        'INSERT INTO samples VALUES(?,?,?,?)',
        ((sid, e, t, v) for e in sorted(ordered_samples) for t, v in ordered_samples[e]),
    )
    if labels:
        conn.executemany('INSERT INTO labels VALUES(?,?,?)', ((sid, t, r) for t, r in labels))
    if metadata is not None:
        conn.execute(
            'INSERT INTO session_metadata('
            'session_id, source, recording_uid, connection_identity, started_at, stopped_at, '
            'stop_reason, consent_confirmed_at, invalid_events, unavailable_events, '
            'duplicate_events, out_of_order_events, ignored_events'
            ') VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                sid,
                metadata.get('source', 'home_assistant_recording'),
                metadata.get('recording_uid'),
                metadata.get('connection_identity'),
                metadata.get('started_at'),
                metadata.get('stopped_at'),
                metadata.get('stop_reason'),
                metadata.get('consent_confirmed_at'),
                int(metadata.get('invalid_events', 0)),
                int(metadata.get('unavailable_events', 0)),
                int(metadata.get('duplicate_events', 0)),
                int(metadata.get('out_of_order_events', 0)),
                int(metadata.get('ignored_events', 0)),
            ),
        )
    return sid


CSRF = secrets.token_urlsafe(32)
_HA_TEST_GUARD = threading.Lock()
recording_manager = RecordingManager(db, persist_experiment, operation_guard=_HA_TEST_GUARD)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    recording_manager.reconcile_startup()
    try:
        yield
    finally:
        recording_manager.shutdown()


app = FastAPI(title='CSI Lab', version=APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
app.mount('/static', StaticFiles(directory=Path(__file__).resolve().parent / 'static'), name='static')
_LAST_HA_TEST_RESULT = None
_LAST_HA_DISCOVERY = None
_LAST_HA_DISCOVERY_STATUS = None
_LAST_HA_CONFIG_NOTICE = None


def reset_ha_test_state():
    """Clear process-local connection test, discovery, and recording state (used by automated tests)."""
    global _LAST_HA_TEST_RESULT, _LAST_HA_DISCOVERY, _LAST_HA_DISCOVERY_STATUS, _LAST_HA_CONFIG_NOTICE
    recording_manager.reset_in_memory_state()
    _LAST_HA_TEST_RESULT = None
    _LAST_HA_DISCOVERY = None
    _LAST_HA_DISCOVERY_STATUS = None
    _LAST_HA_CONFIG_NOTICE = None


def load_ha_sensor_config(conn):
    """Load the persisted single-profile Home Assistant sensor selection from SQLite."""
    row = conn.execute('SELECT * FROM ha_sensor_config WHERE id = 1').fetchone()
    if not row:
        return None
    try:
        sensors = json.loads(row['sensor_entities_json'])
    except (ValueError, TypeError):
        sensors = []
    if not isinstance(sensors, list):
        sensors = []
    return {
        'schema_version': row['schema_version'],
        'connection_identity': row['connection_identity'],
        'label_entity': row['label_entity'],
        'sensors': sorted(str(s) for s in sensors),
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
    }


def _sensor_display_name(entity_id, friendly_name, alias):
    if alias:
        return alias, 'CSI Lab alias'
    if friendly_name:
        return friendly_name, 'Home Assistant friendly name'
    return entity_id, 'Entity ID'


def _availability_badge_html(availability, valid_score=None):
    if availability == 'available':
        if valid_score is True:
            return '<span class="badge ok">Available · valid score</span>'
        return '<span class="badge ok">Available</span>'
    if availability == 'invalid_state':
        return '<span class="badge warn">Available · invalid score</span>'
    if availability == 'unknown':
        return '<span class="badge warn">Unknown</span>'
    return '<span class="badge warn">Unavailable</span>'


def _render_discovery_and_config_section(cfg, conn):
    global _LAST_HA_CONFIG_NOTICE
    notice = _LAST_HA_CONFIG_NOTICE
    _LAST_HA_CONFIG_NOTICE = None

    discovery = _LAST_HA_DISCOVERY
    if discovery is not None and discovery.get('config_fingerprint') != cfg['config_fingerprint']:
        discovery = None

    discovery_status = _LAST_HA_DISCOVERY_STATUS
    if discovery_status is not None and discovery_status.get('config_fingerprint') != cfg['config_fingerprint']:
        discovery_status = None

    saved_cfg = load_ha_sensor_config(conn)
    identity_mismatch = bool(
        saved_cfg is not None and saved_cfg['connection_identity'] != cfg['ws_endpoint']
    )

    entity_pool = set()
    if saved_cfg:
        entity_pool.update(saved_cfg['sensors'])
    if discovery:
        entity_pool.update(s['entity_id'] for s in discovery['sensors'])
    aliases = load_aliases(conn, sorted(entity_pool)) if entity_pool else {}

    discovered_sensor_map = {s['entity_id']: s for s in discovery['sensors']} if discovery else {}
    discovered_helper_map = {h['entity_id']: h for h in discovery['helpers']} if discovery else {}

    attention_issues = []
    if saved_cfg is None:
        config_badge = '<span class="badge">Unsaved</span>'
    elif identity_mismatch:
        config_badge = '<span class="badge warn">Different endpoint</span>'
    elif discovery is None:
        config_badge = '<span class="badge ok">Saved</span>'
    else:
        missing_sensors = [e for e in saved_cfg['sensors'] if e not in discovered_sensor_map]
        unhealthy_sensors = [
            (e, discovered_sensor_map[e]['availability'])
            for e in saved_cfg['sensors']
            if e in discovered_sensor_map and (
                discovered_sensor_map[e]['availability'] != 'available'
                or not discovered_sensor_map[e]['valid_score']
            )
        ]
        missing_helper = saved_cfg['label_entity'] not in discovered_helper_map
        unhealthy_helper = (
            saved_cfg['label_entity'] in discovered_helper_map
            and (
                discovered_helper_map[saved_cfg['label_entity']]['availability'] != 'available'
                or bool(discovered_helper_map[saved_cfg['label_entity']].get('options_issue'))
            )
        )
        if missing_sensors:
            attention_issues.append(
                'Missing saved sensor(s) in latest discovery: '
                + ', '.join(f'<code>{esc(e)}</code>' for e in missing_sensors)
            )
        if unhealthy_sensors:
            attention_issues.append(
                'Unavailable or invalid-score saved sensor(s): '
                + ', '.join(f'<code>{esc(e)}</code> ({esc(av)})' for e, av in unhealthy_sensors)
            )
        if missing_helper:
            attention_issues.append(
                f'Missing saved training-location helper in latest discovery: <code>{esc(saved_cfg["label_entity"])}</code>'
            )
        elif unhealthy_helper:
            h_obj = discovered_helper_map[saved_cfg['label_entity']]
            reason = h_obj.get('options_issue') or h_obj['availability']
            attention_issues.append(
                f'Saved training-location helper needs attention: <code>{esc(saved_cfg["label_entity"])}</code> ({esc(reason)})'
            )
        config_badge = '<span class="badge warn">Needs attention</span>' if attention_issues else '<span class="badge ok">Saved</span>'

    banners = []
    if notice:
        banners.append(f'<div class="diag-item ok"><span class="badge ok">Updated</span>{esc(notice)}</div>')
    if discovery_status is not None and not discovery_status.get('ok'):
        banners.append(
            f'<div class="diag-item err"><span class="badge err">{esc(discovery_status["status_label"])}</span>'
            f'{esc(discovery_status["message"])}</div>'
        )
    if identity_mismatch:
        banners.append(
            f'<div class="diag-item warn"><span class="badge warn">Different endpoint</span>'
            f'Saved sensor configuration belongs to Home Assistant endpoint '
            f'(<code>{esc(saved_cfg["connection_identity"])}</code>) and is not active for the current '
            f'configuration. Discover sensors for the current endpoint and save, or clear the saved configuration.</div>'
        )
    if attention_issues:
        banners.append(
            '<div class="diag-item warn"><span class="badge warn">Needs attention</span>'
            'Saved configuration contains entities that are missing, unavailable, or have invalid states in the '
            'latest discovery snapshot (preserved without silent removal):<ul>'
            + ''.join(f'<li>{item}</li>' for item in attention_issues)
            + '</ul></div>'
        )

    discover_label = 'Refresh discovery' if discovery is not None else 'Discover sensors'
    discover_disabled = '' if cfg['configured'] else ' disabled'
    last_disc_ts = esc(discovery['discovered_at']) if discovery else 'Not discovered yet'
    disc_sensor_cnt = f'{len(discovery["sensors"])}' if discovery else '—'
    disc_helper_cnt = f'{len(discovery["helpers"])}' if discovery else '—'
    inspected_cnt = f'{discovery["total_entities_inspected"]:,}' if discovery else '—'
    disc_limit_mib = HA_DISCOVERY_MAX_MESSAGE_BYTES // (1024 * 1024)

    saved_summary_html = ''
    if saved_cfg is not None:
        saved_sensor_list = ''.join(
            f'<li><strong>{esc(_sensor_display_name(e, (discovered_sensor_map.get(e) or {}).get("friendly_name"), aliases.get(e))[0])}</strong> '
            f'· <code>{esc(e)}</code></li>'
            for e in saved_cfg['sensors']
        )
        helper_fn = (discovered_helper_map.get(saved_cfg['label_entity']) or {}).get('friendly_name')
        helper_disp = helper_fn or saved_cfg['label_entity']
        saved_summary_html = f'''
<div class="diag-item">
  <div class="section-hdr"><strong>Saved sensor configuration</strong>{config_badge}</div>
  <p class="muted"><small>Endpoint: <code>{esc(saved_cfg["connection_identity"])}</code> · Updated {esc(saved_cfg["updated_at"])}</small></p>
  <p><strong>Training-location helper:</strong> {esc(helper_disp)} (<code>{esc(saved_cfg["label_entity"])}</code>)</p>
  <p><strong>Movement-score sensors ({len(saved_cfg["sensors"])} / {MAX_SENSORS}):</strong></p>
  <ul>{saved_sensor_list}</ul>
</div>'''

    clear_form_html = ''
    if saved_cfg is not None:
        clear_form_html = f'''
<form id="ha-clear-form" action="/connections/config/clear" method="post">
  <input type="hidden" name="token" value="{CSRF}">
  <button type="submit" class="danger" id="ha-clear-btn">Clear saved configuration</button>
</form>'''

    selection_form_html = ''
    if discovery is not None:
        active_saved_sensors = set(saved_cfg['sensors']) if (saved_cfg and not identity_mismatch) else set()
        active_saved_helper = saved_cfg['label_entity'] if (saved_cfg and not identity_mismatch) else ''

        # Include discovered sensors plus any missing saved sensors so disappeared entities are never silently dropped.
        all_sensor_ids = sorted(set(discovered_sensor_map) | active_saved_sensors)
        sensor_cards = []
        for idx, eid in enumerate(all_sensor_ids, 1):
            cand = discovered_sensor_map.get(eid)
            checked_attr = ' checked' if eid in active_saved_sensors else ''
            if cand is None:
                disp_name, name_src = _sensor_display_name(eid, None, aliases.get(eid))
                avail_badge = '<span class="badge err">Missing in latest discovery</span>'
            else:
                disp_name, name_src = _sensor_display_name(eid, cand['friendly_name'], aliases.get(eid))
                avail_badge = _availability_badge_html(cand['availability'], cand['valid_score'])
            sensor_cards.append(
                f'<label class="ha-sensor-item" for="ha-sensor-{idx}">'
                f'<input type="checkbox" class="ha-sensor-cb" id="ha-sensor-{idx}" name="sensors" value="{esc(eid)}"{checked_attr}>'
                f'<span class="ha-sensor-meta">'
                f'<strong>{esc(disp_name)}</strong>'
                f'<span class="muted"><small>{esc(name_src)}</small></span>'
                f'<code>{esc(eid)}</code>'
                f'<span>{avail_badge}</span>'
                f'</span></label>'
            )

        if not all_sensor_ids:
            sensors_block = (
                '<p class="note">No eligible <code>sensor.*_movement_score</code> entities were found in the '
                'latest Home Assistant state snapshot.</p>'
            )
        else:
            sensors_block = f'<div class="ha-sensor-grid" id="ha-sensor-grid">{"".join(sensor_cards)}</div>'

        all_helper_ids = sorted(set(discovered_helper_map) | ({active_saved_helper} if active_saved_helper else set()))
        helper_options_html = ['<option value="">-- Select training-location helper --</option>']
        helper_detail_blocks = []
        for hid in all_helper_ids:
            hcand = discovered_helper_map.get(hid)
            selected_attr = ' selected' if hid == active_saved_helper else ''
            if hcand is None:
                label_txt = f'{hid} (Missing in latest discovery)'
                helper_detail_blocks.append(
                    f'<div class="diag-item warn ha-helper-opts" data-helper-entity="{esc(hid)}"{" hidden" if hid != active_saved_helper else ""}>'
                    f'<span class="badge err">Missing in latest discovery</span>'
                    f'Saved helper <code>{esc(hid)}</code> was not returned in the latest discovery snapshot.</div>'
                )
            else:
                h_name = hcand['friendly_name'] or hid
                label_txt = f'{h_name} ({hid}) [{hcand["availability"]}]'
                opts_pills = ''.join(f'<span class="ha-opt-pill">{esc(opt)}</span>' for opt in hcand['options'])
                if not opts_pills:
                    opts_pills = '<span class="muted">No configured options reported.</span>'
                issue_html = (
                    f'<p class="muted"><small>Note: {esc(hcand["options_issue"])}</small></p>'
                    if hcand.get('options_issue') else ''
                )
                helper_detail_blocks.append(
                    f'<div class="diag-item ha-helper-opts" data-helper-entity="{esc(hid)}"{" hidden" if hid != active_saved_helper else ""}>'
                    f'<div>{_availability_badge_html(hcand["availability"])} <strong>Configured helper options</strong> '
                    f'({len(hcand["options"])})</div>'
                    f'{issue_html}'
                    f'<div class="ha-opt-list">{opts_pills}</div>'
                    f'</div>'
                )
            helper_options_html.append(f'<option value="{esc(hid)}"{selected_attr}>{esc(label_txt)}</option>')

        if not all_helper_ids:
            helpers_block = (
                '<p class="note">No eligible <code>input_select.*csi_training_location</code> helper was found '
                'in the latest Home Assistant state snapshot.</p>'
            )
        else:
            helpers_block = (
                f'<label for="ha-helper-select">Training-location helper (select exactly 1)</label>'
                f'<select id="ha-helper-select" name="label_entity" required>{"".join(helper_options_html)}</select>'
                f'{"".join(helper_detail_blocks)}'
            )

        initial_dirty_label = 'Saved' if (saved_cfg and not identity_mismatch) else 'Unsaved'
        initial_dirty_cls = 'ok' if (saved_cfg and not identity_mismatch) else ''
        baseline_sensors_csv = ','.join(sorted(active_saved_sensors))
        save_disabled = '' if (all_sensor_ids and all_helper_ids) else ' disabled'
        selection_form_html = f'''
<form id="ha-config-form" action="/connections/config/save" method="post"
      data-max-sensors="{MAX_SENSORS}"
      data-min-sensors="{MIN_SENSORS}"
      data-baseline-sensors="{esc(baseline_sensors_csv)}"
      data-baseline-helper="{esc(active_saved_helper)}"
      data-has-saved="{"1" if (saved_cfg and not identity_mismatch) else "0"}">
  <input type="hidden" name="token" value="{CSRF}">
  <div class="section-hdr">
    <h3>Movement-score sensors ({MIN_SENSORS}–{MAX_SENSORS})</h3>
    <div>
      <span id="ha-selected-count" class="badge">{len(active_saved_sensors)} / {MAX_SENSORS} selected</span>
      <span id="ha-config-dirty-badge" class="badge {initial_dirty_cls}">{initial_dirty_label}</span>
    </div>
  </div>
  <p class="muted" aria-live="polite"><small id="ha-selection-limit-msg">Discovery availability reflects the snapshot time only and is not continuously polled. Display order is canonical by entity ID.</small></p>
  {sensors_block}
  <h3>Training-location helper</h3>
  {helpers_block}
  <div class="ha-actions">
    <button type="submit" id="ha-save-btn"{save_disabled}>Save sensor configuration</button>
  </div>
</form>'''
    elif cfg['configured']:
        selection_form_html = (
            '<p class="note">Click <strong>Discover sensors</strong> to fetch an explicit one-time '
            '<code>get_states</code> snapshot and configure between 1 and 16 movement-score sensors and 1 '
            'training-location helper.</p>'
        )

    return f'''<section class="panel" id="ha-discovery-panel">
  <div class="section-hdr"><h2>Sensor discovery &amp; selection</h2>{config_badge}</div>
  <p class="muted">Explicit, read-only discovery of <code>sensor.*_movement_score</code> entities and <code>input_select.*csi_training_location</code> helpers. CSI Lab never starts discovery automatically and does not retain measurements or location states in this phase.</p>
  <div class="ha-actions">
    <form id="ha-discover-form" action="/connections/discover" method="post">
      <input type="hidden" name="token" value="{CSRF}">
      <button type="submit" id="ha-discover-btn"{discover_disabled}>{discover_label}</button>
    </form>
    {clear_form_html}
  </div>
  <div class="scroll">
    <table>
      <tbody>
        <tr><th>Last successful discovery</th><td>{last_disc_ts}</td></tr>
        <tr><th>Discovered eligible sensors</th><td>{disc_sensor_cnt}</td></tr>
        <tr><th>Discovered location helpers</th><td>{disc_helper_cnt}</td></tr>
        <tr><th>Entities inspected in snapshot</th><td>{inspected_cnt}</td></tr>
      </tbody>
    </table>
  </div>
  <div class="diag-list">{"".join(banners)}</div>
  {saved_summary_html}
  {selection_form_html}
  <p class="muted"><small>Discovery snapshot ceiling: {disc_limit_mib} MiB per response. Clearing saved configuration preserves all imported experiments and global sensor aliases. Movement scores are derived metrics exported from Home Assistant, not raw CSI.</small></p>
</section>'''


@app.middleware('http')
async def headers(request: Request, call_next):
    length = request.headers.get('content-length')
    if length and length.isdigit() and int(length) > MAX_BYTES + 128 * 1024:
        response = page('Import too large', '<h1>Import too large</h1><p>Maximum CSV size is 5 MiB.</p>', 413)
    else:
        response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response


def csrf(value):
    if not secrets.compare_digest(value, CSRF):
        raise HTTPException(403, 'Invalid form token. Reload CSI Lab and retry.')


@app.get('/health')
def health():
    with closing(db()) as conn:
        conn.execute('SELECT 1').fetchone()
    return {'status': 'ok'}


@app.get('/', response_class=HTMLResponse)
def home():
    with closing(db()) as conn:
        rows = conn.execute(
            'SELECT s.*, m.source AS meta_source, '
            '(SELECT COUNT(*) FROM samples WHERE session_id=s.id) AS n, '
            '(SELECT COUNT(*) FROM labels WHERE session_id=s.id) AS l, '
            '(SELECT COUNT(DISTINCT entity) FROM samples WHERE session_id=s.id) AS sc '
            'FROM sessions s LEFT JOIN session_metadata m ON m.session_id = s.id ORDER BY s.id DESC'
        ).fetchall()
    listing = ''.join(
        f'<tr><td><a href="/sessions/{r["id"]}">{esc(r["name"])}</a>'
        f'{" <span class=" + chr(34) + "badge ok" + chr(34) + ">HA recording</span>" if r["meta_source"] == "home_assistant_recording" else ""}'
        f'</td><td>{esc(r["imported"])}</td><td class="num">{r["sc"]}</td><td class="num">{r["n"]:,}</td><td class="num">{r["l"]:,}</td></tr>'
        for r in rows
    )
    if not listing:
        listing = '<tr><td colspan="5" class="muted">No experiments imported yet.</td></tr>'
    compare_cta = '<a href="/compare">Compare experiments →</a>' if len(rows) >= MIN_COMPARE_SESSIONS else ''
    return page(
        'Experiments',
        f'''<h1>Wireless sensing experiments</h1><p class="muted">Review manually labeled Home Assistant recordings, check data quality, and compare independent experiments offline.</p><div class="metrics"><div class="metric"><span class="muted">Experiments</span><strong>{len(rows)}</strong></div><div class="metric"><span class="muted">Measurements</span><strong>{sum(r['n'] for r in rows):,}</strong></div><div class="metric"><span class="muted">Label records</span><strong>{sum(r['l'] for r in rows):,}</strong></div></div><section class="panel"><h2>Import an experiment</h2><form action="/import" method="post" enctype="multipart/form-data"><input type="hidden" name="token" value="{CSRF}"><label for="name">Experiment name</label><input id="name" name="name" type="text" maxlength="100" required placeholder="Experiment 001"><label for="file">Home Assistant history CSV</label><input id="file" name="file" type="file" accept=".csv,text/csv" required><label class="check"><input type="checkbox" name="consent" value="yes" required> This recording contains only my own or explicitly consented experimental data.</label><button type="submit">Import experiment</button></form><p class="muted"><small>Select {MIN_SENSORS}–{MAX_SENSORS} Movement Score sensors and 1 CSI Training Location helper. Use a separate export for each independent recording. Up to 5 MiB and 100,000 rows. No cloud processing.</small></p></section><section class="panel"><div class="section-hdr"><h2>Experiment library</h2>{compare_cta}</div><div class="scroll"><table><thead><tr><th>Experiment</th><th>Imported</th><th class="num">Sensors</th><th class="num">Measurements</th><th class="num">Labels</th></tr></thead><tbody>{listing}</tbody></table></div></section>''',
        active_nav='experiments',
    )


@app.get('/connections', response_class=HTMLResponse)
def connections_page():
    cfg = inspect_ha_config()
    last = _LAST_HA_TEST_RESULT
    if last is not None and last.get('config_fingerprint') != cfg['config_fingerprint']:
        last = None

    if cfg['configured']:
        cfg_badge = '<span class="badge ok">Configured</span>'
    elif cfg['config_state'] == 'not_configured':
        cfg_badge = '<span class="badge">Not configured</span>'
    else:
        cfg_badge = f'<span class="badge warn">{esc(cfg["config_status_label"])}</span>'

    if cfg['secure_transport']:
        transport_badge = f'<span class="badge ok">TLS verification required</span> {esc(cfg["transport_security"])}'
    elif cfg['transport_mode'] == 'plaintext_lan':
        transport_badge = f'<span class="badge warn">Unencrypted private LAN</span> {esc(cfg["transport_security"])}'
    elif cfg['transport_mode'] == 'plaintext_loopback':
        transport_badge = f'<span class="badge warn">Dev loopback only</span> {esc(cfg["transport_security"])}'
    elif cfg['transport_mode'] == 'blocked':
        transport_badge = f'<span class="badge err">Blocked</span> {esc(cfg["transport_security"])}'
    else:
        transport_badge = esc(cfg['transport_security'])

    token_display = f'Yes — {esc(cfg["token_file_status"])}' if cfg['token_file_configured'] else 'No — Not configured'
    if cfg['transport_mode'] in {'plaintext_lan', 'plaintext_loopback'}:
        ca_display = (
            'Yes (unused for plaintext transport)' if cfg['ca_file_configured'] else 'Not applicable (plaintext transport)'
        )
    else:
        ca_display = f'Yes — {esc(cfg["ca_file_status"])}' if cfg['ca_file_configured'] else 'No — System trust store'

    plaintext_warning_html = ''
    if cfg['plaintext_warning']:
        plaintext_warning_html = (
            f'<div class="diag-item warn"><span class="badge warn">Plaintext warning</span>'
            f'{esc(cfg["plaintext_warning"])}</div>'
        )

    if last is not None:
        if last['ok']:
            result_badge = f'<span class="badge ok">{esc(last["status_label"])}</span>'
            diag_box = (
                f'<div class="diag-item ok"><span class="badge ok">Verified</span>'
                f'{esc(last["message"])} No persistent WebSocket connection remains open.</div>'
            )
        else:
            result_badge = f'<span class="badge err">{esc(last["status_label"])}</span>'
            diag_box = (
                f'<div class="diag-item err"><span class="badge err">{esc(last["status_label"])}</span>'
                f'{esc(last["message"])}</div>'
            )
        if last['tls_verified']:
            tls_status_display = f'<span class="badge ok">Verified</span> {esc(last["tls_verification_status"])}'
        elif last['status'] == 'tls_error':
            tls_status_display = f'<span class="badge err">Failed</span> {esc(last["tls_verification_status"])}'
        elif not cfg['secure_transport']:
            tls_status_display = f'<span class="badge warn">None</span> {esc(last["tls_verification_status"])}'
        else:
            tls_status_display = esc(last['tls_verification_status'])
        ha_version_display = esc(last['ha_version']) if last.get('ha_version') else '—'
        tested_at_display = esc(last['tested_at'])
    else:
        result_badge = '<span class="badge">Not tested yet</span>'
        if cfg['secure_transport']:
            tls_status_display = 'Pending — TLS certificate and hostname verification runs on Test connection'
        elif cfg['transport_mode'] in {'plaintext_lan', 'plaintext_loopback'}:
            tls_status_display = '<span class="badge warn">None</span> Unencrypted plaintext transport configured'
        else:
            tls_status_display = '—'
        ha_version_display = '—'
        tested_at_display = '—'
        if cfg['error_message']:
            sev = 'warn' if cfg['config_state'] == 'not_configured' else 'err'
            badge_cls = 'warn' if cfg['config_state'] == 'not_configured' else 'err'
            diag_box = (
                f'<div class="diag-item {sev}"><span class="badge {badge_cls}">{esc(cfg["config_status_label"])}</span>'
                f'{esc(cfg["error_message"])}</div>'
            )
        else:
            diag_box = (
                '<div class="diag-item"><span class="badge">Ready</span>'
                'Configuration checks passed. Click <strong>Test connection</strong> to perform an explicit '
                'WebSocket authentication handshake. CSI Lab never connects automatically on startup or page load.</div>'
            )

    with closing(db()) as conn:
        discovery_section_html = _render_discovery_and_config_section(cfg, conn)

    body = f'''<h1>Connections</h1>
<p class="muted">Operator-managed Home Assistant WebSocket connectivity and authentication verification. Offline CSV imports and experiment reviews continue to work without configuring Home Assistant.</p>
<section class="panel">
  <div class="section-hdr"><h2>{esc(cfg["integration"])}</h2>{cfg_badge}</div>
  <div class="scroll">
    <table>
      <tbody>
        <tr><th>Integration</th><td>{esc(cfg["integration"])}</td></tr>
        <tr><th>Configuration status</th><td>{esc(cfg["config_status_label"])}</td></tr>
        <tr><th>Server address</th><td><code>{esc(cfg["sanitized_url"])}</code></td></tr>
        <tr><th>Token file configured</th><td>{token_display}</td></tr>
        <tr><th>Custom CA bundle</th><td>{ca_display}</td></tr>
        <tr><th>Transport security policy</th><td>{transport_badge}</td></tr>
        <tr><th>TLS verification status</th><td>{tls_status_display}</td></tr>
        <tr><th>Most recent connection test</th><td>{result_badge}</td></tr>
        <tr><th>Home Assistant version</th><td>{ha_version_display}</td></tr>
        <tr><th>Last test timestamp</th><td>{tested_at_display}</td></tr>
      </tbody>
    </table>
  </div>
  <div class="diag-list">{plaintext_warning_html}{diag_box}</div>
  <form id="ha-test-form" action="/connections/test" method="post">
    <input type="hidden" name="token" value="{CSRF}">
    <button type="submit" id="ha-test-btn">Test connection</button>
  </form>
  <p class="muted"><small>Each test opens a single bounded WebSocket connection to <code>/api/websocket</code>, completes the <code>auth_required</code> / <code>auth</code> handshake, and closes immediately. No events are subscribed, no entity states are retrieved, and no experimental data is recorded.</small></p>
</section>
{discovery_section_html}
<section class="panel">
  <h2>Operator configuration &amp; security boundary</h2>
  <ul>
    <li><strong>Environment &amp; secret files:</strong> Configure <code>{ENV_HA_URL}</code> (<code>https://</code> preferred with verified TLS), <code>{ENV_HA_TOKEN_FILE}</code> (read-only secret file owned by the non-root service user), and optionally <code>{ENV_HA_CA_FILE}</code> for a private Certificate Authority. Plaintext HTTP/WS on a private LAN requires explicit opt-in via <code>{ENV_HA_ALLOW_INSECURE_LAN}=1</code> and is restricted to literal RFC 1918 IPv4 or IPv6 unique-local (<code>fc00::/7</code>) addresses.</li>
    <li><strong>Credential protection:</strong> Long-lived access tokens are read only server-side, never stored in SQLite, HTML, cookies, URLs, or logs, and grant broad Home Assistant API access—use a dedicated non-administrator account when supported and rotate/revoke tokens in Home Assistant if exposed.</li>
    <li><strong>Separate from CSI Lab user access:</strong> Authenticating to Home Assistant verifies CSI Lab's connection to Home Assistant; it does not add user login to CSI Lab. Keep CSI Lab bound to loopback (<code>127.0.0.1</code>).</li>
  </ul>
</section>'''
    return page(
        'Connections',
        body,
        scripts='<script src="/static/connections.js" defer></script>',
        active_nav='connections',
    )


@app.post('/connections/test')
async def connections_test(token: str = Form(...)):
    csrf(token)
    if not _HA_TEST_GUARD.acquire(blocking=False):
        return page(
            'Connection test in progress',
            '<h1>Connection test already in progress</h1>'
            '<p>A Home Assistant connection test or discovery request is currently running. Wait for it to complete and reload Connections.</p>'
            '<p><a href="/connections">← Return to Connections</a></p>',
            status=429,
            active_nav='connections',
        )
    try:
        if recording_manager.is_active_operation():
            return page(
                'Recording in progress',
                '<h1>Recording in progress</h1>'
                '<p>Cannot run a connection test while an experimental recording is active. Stop the active recording first.</p>'
                '<p><a href="/record">Open Record workspace</a> · <a href="/connections">← Return to Connections</a></p>',
                status=409,
                active_nav='connections',
            )
        result = await test_ha_connection()
        global _LAST_HA_TEST_RESULT
        _LAST_HA_TEST_RESULT = result
    finally:
        _HA_TEST_GUARD.release()
    return RedirectResponse('/connections', status_code=303)


@app.post('/connections/discover')
async def connections_discover(token: str = Form(...)):
    csrf(token)
    if not _HA_TEST_GUARD.acquire(blocking=False):
        return page(
            'Home Assistant operation in progress',
            '<h1>Home Assistant operation already in progress</h1>'
            '<p>Another connection test or discovery request is currently running. Wait for it to complete and reload Connections.</p>'
            '<p><a href="/connections">← Return to Connections</a></p>',
            status=429,
            active_nav='connections',
        )
    try:
        if recording_manager.is_active_operation():
            return page(
                'Recording in progress',
                '<h1>Recording in progress</h1>'
                '<p>Cannot run sensor discovery while an experimental recording is active. Stop the active recording first.</p>'
                '<p><a href="/record">Open Record workspace</a> · <a href="/connections">← Return to Connections</a></p>',
                status=409,
                active_nav='connections',
            )
        result = await discover_ha_entities()
        global _LAST_HA_DISCOVERY, _LAST_HA_DISCOVERY_STATUS
        _LAST_HA_DISCOVERY_STATUS = {
            'ok': result['ok'],
            'status': result['status'],
            'status_label': result['status_label'],
            'message': result['message'],
            'config_fingerprint': result['config_fingerprint'],
        }
        if result['ok']:
            _LAST_HA_DISCOVERY = result
    finally:
        _HA_TEST_GUARD.release()
    return RedirectResponse('/connections', status_code=303)


@app.post('/connections/config/save')
async def connections_config_save(request: Request):
    form = await request.form()
    csrf(str(form.get('token', '')))
    if not _HA_TEST_GUARD.acquire(blocking=False):
        return page(
            'Home Assistant operation in progress',
            '<h1>Home Assistant operation in progress</h1>'
            '<p>Cannot modify saved configuration while another Home Assistant operation is starting or running.</p>'
            '<p><a href="/connections">← Return to Connections</a></p>',
            status=409,
            active_nav='connections',
        )
    try:
        if recording_manager.is_active_operation():
            return page(
                'Recording in progress',
                '<h1>Recording in progress</h1>'
                '<p>Cannot modify saved Home Assistant sensor configuration while an experimental recording is active.</p>'
                '<p><a href="/record">Open Record workspace</a> · <a href="/connections">← Return to Connections</a></p>',
                status=409,
                active_nav='connections',
            )

        cfg = inspect_ha_config()
        if not cfg['configured'] or not cfg['ws_endpoint']:
            return page(
                'Configuration rejected',
                '<h1>Configuration rejected</h1>'
                '<p>Home Assistant connection configuration must be valid before saving sensor selections.</p>'
                '<p><a href="/connections">← Return to Connections</a></p>',
                status=400,
                active_nav='connections',
            )

        discovery = _LAST_HA_DISCOVERY
        if discovery is None or not discovery.get('ok') or discovery.get('config_fingerprint') != cfg['config_fingerprint']:
            return page(
                'Discovery required',
                '<h1>Discovery snapshot required</h1>'
                '<p>Run sensor discovery for the current Home Assistant configuration before saving selections.</p>'
                '<p><a href="/connections">← Return to Connections</a></p>',
                status=400,
                active_nav='connections',
            )

        raw_sensors = [str(v).strip() for v in form.getlist('sensors') if str(v).strip()]
        if len(raw_sensors) != len(set(raw_sensors)):
            return page(
                'Invalid sensor selection',
                '<h1>Invalid sensor selection</h1>'
                '<p>Duplicate movement-score entity IDs are not permitted.</p>'
                '<p><a href="/connections">← Return to Connections</a></p>',
                status=400,
                active_nav='connections',
            )
        if len(raw_sensors) < MIN_SENSORS or len(raw_sensors) > MAX_SENSORS:
            return page(
                'Invalid sensor selection',
                f'<h1>Invalid sensor selection</h1>'
                f'<p>Select between {MIN_SENSORS} and {MAX_SENSORS} movement-score sensors (received {len(raw_sensors)}).</p>'
                f'<p><a href="/connections">← Return to Connections</a></p>',
                status=400,
                active_nav='connections',
            )

        discovered_sensors = {s['entity_id'] for s in discovery['sensors']}
        for eid in raw_sensors:
            if not is_movement_score_entity(eid) or eid not in discovered_sensors:
                return page(
                    'Invalid sensor selection',
                    f'<h1>Invalid sensor selection</h1>'
                    f'<p>Selected sensor <code>{esc(eid)}</code> is not an eligible sensor in the current discovery snapshot.</p>'
                    f'<p><a href="/connections">← Return to Connections</a></p>',
                    status=400,
                    active_nav='connections',
                )

        label_entity = str(form.get('label_entity', '')).strip()
        discovered_helpers = {h['entity_id'] for h in discovery['helpers']}
        if not label_entity or not is_training_location_entity(label_entity) or label_entity not in discovered_helpers:
            return page(
                'Invalid helper selection',
                '<h1>Invalid training-location helper</h1>'
                '<p>Select exactly one eligible <code>input_select.*csi_training_location</code> helper from the current discovery snapshot.</p>'
                '<p><a href="/connections">← Return to Connections</a></p>',
                status=400,
                active_nav='connections',
            )

        sorted_sensors = sorted(raw_sensors)
        now_str = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        with closing(db()) as conn, conn:
            existing = conn.execute('SELECT created_at FROM ha_sensor_config WHERE id = 1').fetchone()
            created_at = existing['created_at'] if existing else now_str
            conn.execute(
                'INSERT INTO ha_sensor_config(id, schema_version, connection_identity, label_entity, sensor_entities_json, created_at, updated_at) '
                'VALUES(1, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(id) DO UPDATE SET '
                'schema_version=excluded.schema_version, '
                'connection_identity=excluded.connection_identity, '
                'label_entity=excluded.label_entity, '
                'sensor_entities_json=excluded.sensor_entities_json, '
                'updated_at=excluded.updated_at',
                (1, cfg['ws_endpoint'], label_entity, json.dumps(sorted_sensors), created_at, now_str),
            )
        global _LAST_HA_CONFIG_NOTICE
        _LAST_HA_CONFIG_NOTICE = f'Saved {len(sorted_sensors)} movement-score sensor(s) and helper {label_entity}.'
    finally:
        _HA_TEST_GUARD.release()
    return RedirectResponse('/connections', status_code=303)


@app.post('/connections/config/clear')
def connections_config_clear(token: str = Form(...)):
    csrf(token)
    if not _HA_TEST_GUARD.acquire(blocking=False):
        return page(
            'Home Assistant operation in progress',
            '<h1>Home Assistant operation in progress</h1>'
            '<p>Cannot clear saved configuration while another Home Assistant operation is starting or running.</p>'
            '<p><a href="/connections">← Return to Connections</a></p>',
            status=409,
            active_nav='connections',
        )
    try:
        if recording_manager.is_active_operation():
            return page(
                'Recording in progress',
                '<h1>Recording in progress</h1>'
                '<p>Cannot clear saved Home Assistant sensor configuration while an experimental recording is active.</p>'
                '<p><a href="/record">Open Record workspace</a> · <a href="/connections">← Return to Connections</a></p>',
                status=409,
                active_nav='connections',
            )
        with closing(db()) as conn, conn:
            conn.execute('DELETE FROM ha_sensor_config WHERE id = 1')
        global _LAST_HA_CONFIG_NOTICE
        _LAST_HA_CONFIG_NOTICE = 'Cleared saved Home Assistant sensor configuration. Imported experiments and sensor aliases were preserved.'
    finally:
        _HA_TEST_GUARD.release()
    return RedirectResponse('/connections', status_code=303)


def _fmt_duration_hms(seconds):
    s = max(0, int(seconds or 0))
    mins, rem = divmod(s, 60)
    return f'{mins}m {rem:02d}s'


def _render_record_page_html(status_data, ha_cfg, saved_cfg, aliases):
    st = status_data['status']
    max_mins = MAX_RECORDING_DURATION_SECONDS // 60
    limits_txt = f'Maximum {max_mins} minutes, {MAX_RECORDING_ROWS:,} combined rows, and {MAX_SENSORS} movement-score sensors.'

    warnings = []
    if ha_cfg.get('plaintext_warning'):
        warnings.append(
            f'<div class="diag-item warn"><span class="badge warn">Plaintext warning</span>{esc(ha_cfg["plaintext_warning"])}</div>'
        )
    for amb in recording_manager.get_ambiguous_drafts():
        warnings.append(
            f'<div class="diag-item warn"><span class="badge warn">Review draft #{amb["recording_id"]}</span>'
            f'Retained draft <strong>{esc(amb["name"])}</strong> (status <code>{esc(amb["status"])}</code>) '
            f'for operator review without deleting data: {esc(amb["reason"])}</div>'
        )

    if st in ACTIVE_RECORDING_STATES:
        sensors = status_data['sensors']
        sensor_rows = ''.join(
            f'<tr><td><strong>{esc(aliases.get(e) or e)}</strong><br><code>{esc(e)}</code></td>'
            f'<td class="num" data-sensor-count="{esc(e)}">{status_data["per_sensor_counts"].get(e, 0):,}</td>'
            f'<td data-sensor-status="{esc(e)}">{esc(status_data["per_sensor_status"].get(e, "available"))}</td></tr>'
            for e in sensors
        )
        panel_html = f'''
<section class="panel" id="rec-live-panel" data-active="1">
  <div class="section-hdr"><h2>Active recording: {esc(status_data["name"])}</h2><span class="badge ok" id="rec-status-badge">{esc(st)}</span></div>
  <p class="note">This explicitly started recording continues on the server independently of your browser tab or refreshes until you click <strong>Stop recording</strong>, reach a safety limit, or encounter an interruption.</p>
  <div class="metrics">
    <div class="metric"><span class="muted">Elapsed</span><strong id="rec-elapsed">{_fmt_duration_hms(status_data["elapsed_s"])}</strong></div>
    <div class="metric"><span class="muted">Measurements</span><strong id="rec-sample-count">{status_data["sample_count"]:,}</strong></div>
    <div class="metric"><span class="muted">Label changes</span><strong id="rec-label-count">{status_data["label_count"]:,}</strong></div>
    <div class="metric"><span class="muted">Current label</span><strong id="rec-current-label">{esc(status_data["current_label"] or "—")}</strong></div>
  </div>
  <div class="scroll">
    <table>
      <thead><tr><th>Sensor</th><th class="num">Measurements</th><th>Latest status</th></tr></thead>
      <tbody>{sensor_rows}</tbody>
    </table>
  </div>
  <p class="muted"><small>
    Helper: <code>{esc(status_data["label_entity"])}</code> ·
    Invalid: <span id="rec-invalid-count">{status_data["invalid_events"]}</span> ·
    Unavailable: <span id="rec-unavail-count">{status_data["unavailable_events"]}</span> ·
    Duplicate: <span id="rec-dup-count">{status_data["duplicate_events"]}</span> ·
    Out-of-order: <span id="rec-ooo-count">{status_data["out_of_order_events"]}</span>
  </small></p>
  <p class="muted"><small>{limits_txt} Status refreshes via local CSI Lab polling without opening extra Home Assistant connections.</small></p>
  <form id="rec-stop-form" action="/record/stop" method="post">
    <input type="hidden" name="token" value="{CSRF}">
    <button type="submit" class="danger" id="rec-stop-btn">Stop recording</button>
  </form>
</section>'''
    elif st in PENDING_DRAFT_STATES:
        sensors = status_data['sensors']
        counts = status_data['per_sensor_counts']
        empty_sensors = status_data.get('missing_sensors') or [e for e in sensors if counts.get(e, 0) == 0]
        finalizable = bool(status_data['sample_count'] > 0 and not empty_sensors)
        sensor_rows = ''.join(
            f'<tr><td><strong>{esc(aliases.get(e) or e)}</strong><br><code>{esc(e)}</code></td>'
            f'<td class="num">{counts.get(e, 0):,}</td>'
            f'<td>{"<span class=" + chr(34) + "badge err" + chr(34) + ">Missing (0)</span>" if counts.get(e, 0) == 0 else "<span class=" + chr(34) + "badge ok" + chr(34) + ">Present</span>"}</td></tr>'
            for e in sensors
        )
        draft_banners = []
        cat_label = status_data.get('stop_category_label') or ('Interrupted recording' if st == STATE_INTERRUPTED else 'Stopped')
        if st == STATE_INTERRUPTED:
            draft_banners.append(
                f'<div class="diag-item warn"><span class="badge warn">{esc(cat_label)}</span>'
                f'{esc(status_data["error_message"] or status_data["stop_reason_text"] or "Recording was interrupted.")} '
                f'Collection is not resumed or backfilled automatically. Committed rows in SQLite are preserved; '
                f'if termination was abrupt, up to one uncommitted in-memory batch (up to 25 events / 0.5s) may not have been persisted.</div>'
            )
            if status_data.get('duration_uncertain'):
                draft_banners.append(
                    '<div class="diag-item warn"><span class="badge warn">Timing uncertainty</span>'
                    'The restart-detection timestamp reflects when CSI Lab restarted and detected the unfinished draft, '
                    'not the exact moment collection stopped. Recorded duration is an upper bound up to restart detection; '
                    'refer to the last committed measurement/label timestamp below.</div>'
                )
        elif status_data.get('stop_reason') in {'duration_limit_reached', 'row_limit_reached'}:
            draft_banners.append(
                f'<div class="diag-item warn"><span class="badge warn">{esc(cat_label)}</span>'
                f'{esc(status_data["stop_reason_text"])}</div>'
            )
        else:
            draft_banners.append(
                f'<div class="diag-item ok"><span class="badge ok">{esc(cat_label)}</span>'
                f'{esc(status_data["stop_reason_text"] or "Recording stopped cleanly.")}</div>'
            )
        if not finalizable:
            missing_txt = ', '.join(f'<code>{esc(e)}</code>' for e in empty_sensors)
            draft_banners.append(
                f'<div class="diag-item err"><span class="badge err">Cannot finalize</span>'
                f'One or more selected sensors recorded 0 committed measurements ({missing_txt or "none"}). '
                f'CSI Lab refuses to fabricate placeholder samples or silently drop selected sensor identities. '
                f'This draft is retained until you explicitly discard it.</div>'
            )
        else:
            draft_banners.append(
                '<div class="diag-item ok"><span class="badge ok">Eligible to save</span>'
                'All selected sensors recorded at least 1 committed measurement. Saving promotes this draft '
                'to the authoritative experiment library and removes temporary draft copies atomically.</div>'
            )
        if status_data['label_count'] == 0:
            draft_banners.append(
                '<div class="diag-item warn"><span class="badge warn">No label changes</span>'
                'No training-location label transitions were recorded during this session (0 closed labeled visits).</div>'
            )
        elif status_data.get('current_label') and status_data['current_label'].casefold() not in INACTIVE:
            draft_banners.append(
                f'<div class="diag-item warn"><span class="badge warn">Unfinished active label</span>'
                f'The final label "{esc(status_data["current_label"])}" remained active when collection stopped or was interrupted and is not automatically closed.</div>'
            )
        save_disabled = '' if finalizable else ' disabled'
        rid = status_data['recording_id']
        badge_cls = 'warn' if st == STATE_INTERRUPTED else 'ok'
        stop_label = 'Restart detected at' if status_data.get('duration_uncertain') else 'Stopped at'
        dur_suffix = ' (upper bound to restart detection)' if status_data.get('duration_uncertain') else ''
        final_badge = '<span class="badge ok">Eligible</span>' if finalizable else '<span class="badge err">Not eligible</span>'
        missing_summary = ', '.join(f'<code>{esc(e)}</code>' for e in empty_sensors) if empty_sensors else 'None'
        panel_html = f'''
<section class="panel" id="rec-summary-panel">
  <div class="section-hdr"><h2>Recording draft awaiting review: {esc(status_data["name"])}</h2><span class="badge {badge_cls}">{esc(cat_label)}</span></div>
  <div class="diag-list">{"".join(draft_banners)}</div>
  <div class="metrics">
    <div class="metric"><span class="muted">Duration{esc(dur_suffix)}</span><strong>{_fmt_duration_hms(status_data["elapsed_s"])}</strong></div>
    <div class="metric"><span class="muted">Committed measurements</span><strong>{status_data["sample_count"]:,}</strong></div>
    <div class="metric"><span class="muted">Label changes</span><strong>{status_data["label_count"]:,}</strong></div>
    <div class="metric"><span class="muted">Last label</span><strong>{esc(status_data["current_label"] or "—")}</strong></div>
  </div>
  <div class="scroll">
    <table>
      <tbody>
        <tr><th>Status classification</th><td>{esc(cat_label)} ({esc(status_data["stop_reason_text"] or "—")})</td></tr>
        <tr><th>Started at</th><td>{esc(status_data["started_at"] or "—")}</td></tr>
        <tr><th>Last committed measurement/label</th><td>{esc(status_data.get("last_committed_at") or "—")}</td></tr>
        <tr><th>{stop_label}</th><td>{esc(status_data["stopped_at"] or "—")}</td></tr>
        <tr><th>Training-location helper</th><td><code>{esc(status_data["label_entity"])}</code></td></tr>
        <tr><th>Missing sensor streams</th><td>{missing_summary}</td></tr>
        <tr><th>Finalization requirements</th><td>{final_badge} (1–{MAX_SENSORS} selected sensors, each with ≥ 1 measurement)</td></tr>
        <tr><th>Event quality counters</th><td>Invalid: {status_data["invalid_events"]} · Unavailable: {status_data["unavailable_events"]} · Duplicate: {status_data["duplicate_events"]} · Out-of-order: {status_data["out_of_order_events"]} · Ignored: {status_data["ignored_events"]}</td></tr>
      </tbody>
    </table>
  </div>
  <div class="scroll">
    <table>
      <thead><tr><th>Selected sensor</th><th class="num">Committed measurements</th><th>Stream status</th></tr></thead>
      <tbody>{sensor_rows}</tbody>
    </table>
  </div>
  <div class="ha-actions">
    <form id="rec-save-form" action="/record/{rid}/save" method="post">
      <input type="hidden" name="token" value="{CSRF}">
      <button type="submit" id="rec-save-btn"{save_disabled}>Save experiment</button>
    </form>
  </div>
  <section class="panel">
    <h3>Discard recording draft</h3>
    <p class="muted">Discarding permanently deletes only this temporary recording draft and preserves all finalized experiments, sensor aliases, and saved Home Assistant configuration.</p>
    <form id="rec-discard-form" action="/record/{rid}/discard" method="post">
      <input type="hidden" name="token" value="{CSRF}">
      <label class="check"><input type="checkbox" name="confirm" value="yes" required> Confirm permanent deletion of this recording draft.</label>
      <button type="submit" class="danger" id="rec-discard-btn">Discard recording</button>
    </form>
  </section>
</section>'''
    else:
        outcome_html = ''
        if st == STATE_SAVED and status_data.get('finalized_session_id'):
            sid = status_data['finalized_session_id']
            outcome_html = (
                f'<div class="diag-item ok"><span class="badge ok">Saved</span>'
                f'Saved experiment <strong>{esc(status_data["name"])}</strong> ({status_data["sample_count"]:,} measurements). '
                f'<a href="/sessions/{sid}">Open finalized experiment →</a></div>'
            )
        elif st == STATE_DISCARDED:
            outcome_html = (
                '<div class="diag-item"><span class="badge">Discarded</span>'
                'Recording draft was discarded. Existing experiments and saved sensor configuration were preserved.</div>'
            )

        ready_to_start = False
        preflight_notes = []
        if not ha_cfg['configured']:
            preflight_notes.append(
                'Home Assistant connection is not configured or invalid. <a href="/connections">Check Connections →</a>'
            )
        if saved_cfg is None:
            preflight_notes.append(
                'No saved Home Assistant sensor configuration found. <a href="/connections">Discover and save sensors →</a>'
            )
        elif ha_cfg.get('ws_endpoint') and saved_cfg['connection_identity'] != ha_cfg['ws_endpoint']:
            preflight_notes.append(
                f'Saved configuration belongs to <code>{esc(saved_cfg["connection_identity"])}</code>, which does not match '
                f'the active endpoint <code>{esc(ha_cfg["ws_endpoint"])}</code>. <a href="/connections">Update selection on Connections →</a>'
            )
        else:
            ready_to_start = bool(ha_cfg['configured'])

        if saved_cfg is not None:
            sensor_items = ''.join(
                f'<li><strong>{esc(aliases.get(e) or e)}</strong> · <code>{esc(e)}</code></li>'
                for e in saved_cfg['sensors']
            )
            cfg_summary = (
                f'<div class="diag-item">'
                f'<p><strong>Saved sensor selection ({len(saved_cfg["sensors"])} / {MAX_SENSORS}):</strong></p>'
                f'<ul>{sensor_items}</ul>'
                f'<p><strong>Training-location helper:</strong> <code>{esc(saved_cfg["label_entity"])}</code></p>'
                f'<p class="muted"><small>Endpoint: <code>{esc(saved_cfg["connection_identity"])}</code></small></p>'
                f'</div>'
            )
        else:
            cfg_summary = '<p class="note">No saved Home Assistant sensor configuration yet.</p>'

        preflight_html = ''.join(
            f'<div class="diag-item warn"><span class="badge warn">Prerequisite</span>{note}</div>'
            for note in preflight_notes
        )
        start_disabled = '' if ready_to_start else ' disabled'
        panel_html = f'''
<section class="panel" id="rec-start-panel">
  <div class="section-hdr"><h2>Start experimental recording</h2><span class="badge">Idle</span></div>
  <div class="diag-list">{outcome_html}{preflight_html}</div>
  {cfg_summary}
  <form id="rec-start-form" action="/record/start" method="post">
    <input type="hidden" name="token" value="{CSRF}">
    <label for="rec-name">Experiment name</label>
    <input id="rec-name" name="name" type="text" maxlength="{MAX_EXPERIMENT_NAME_LENGTH}" required placeholder="Experiment 001">
    <label class="check"><input type="checkbox" name="consent" value="yes" required> All participants have explicitly consented to this experimental recording.</label>
    <button type="submit" id="rec-start-btn"{start_disabled}>Start recording</button>
  </form>
  <p class="muted"><small>Before starting, CSI Lab verifies via Home Assistant <code>subscribe_entities</code> that all selected sensors are available and the training-location helper is set to <code>Not Training</code>. Existing snapshot values are not counted as measurements; only state changes occurring after recording starts are recorded. {limits_txt}</small></p>
</section>'''

    return f'''<h1>Record experiment</h1>
<p class="muted">Explicitly start and stop consent-based Home Assistant movement-score recordings using your saved sensor configuration. Measurements are derived movement scores, not raw CSI.</p>
<div class="diag-list">{"".join(warnings)}</div>
{panel_html}'''


@app.get('/record', response_class=HTMLResponse)
def record_page():
    status_data = recording_manager.get_status()
    ha_cfg = inspect_ha_config()
    with closing(db()) as conn:
        saved_cfg = load_ha_sensor_config(conn)
        entity_pool = set(status_data.get('sensors') or [])
        if saved_cfg:
            entity_pool.update(saved_cfg['sensors'])
        aliases = load_aliases(conn, sorted(entity_pool)) if entity_pool else {}
    return page(
        'Record',
        _render_record_page_html(status_data, ha_cfg, saved_cfg, aliases),
        scripts='<script src="/static/record.js" defer></script>',
        active_nav='record',
    )


@app.get('/record/status')
def record_status():
    return recording_manager.get_status()


@app.post('/record/start')
def record_start(name: str = Form(''), consent: str = Form(''), token: str = Form(...)):
    csrf(token)
    try:
        recording_manager.start_recording(name=name, consent=consent)
    except RecordingError as err:
        return page(
            'Recording start rejected',
            f'<h1>Unable to start recording</h1><p>{esc(err.message)}</p><p><a href="/record">← Return to Record</a></p>',
            status=err.status_code,
            active_nav='record',
        )
    return RedirectResponse('/record', status_code=303)


@app.post('/record/stop')
def record_stop(token: str = Form(...)):
    csrf(token)
    recording_manager.stop_recording('manual_stop')
    return RedirectResponse('/record', status_code=303)


@app.post('/record/{rid}/save')
def record_save(rid: int, token: str = Form(...)):
    csrf(token)
    try:
        recording_manager.save_recording(rid)
    except RecordingError as err:
        return page(
            'Save rejected',
            f'<h1>Unable to save experiment</h1><p>{esc(err.message)}</p><p><a href="/record">← Return to Record</a></p>',
            status=err.status_code,
            active_nav='record',
        )
    return RedirectResponse('/record', status_code=303)


@app.post('/record/{rid}/discard')
def record_discard(rid: int, token: str = Form(...), confirm: str = Form('')):
    csrf(token)
    try:
        recording_manager.discard_recording(rid, confirm)
    except RecordingError as err:
        return page(
            'Discard rejected',
            f'<h1>Unable to discard recording</h1><p>{esc(err.message)}</p><p><a href="/record">← Return to Record</a></p>',
            status=err.status_code,
            active_nav='record',
        )
    return RedirectResponse('/record', status_code=303)


@app.get('/about', response_class=HTMLResponse)
def about():
    return page(
        'About',
        f'''<h1>About CSI Lab</h1>
<p class="muted">A local-first, consent-based offline research workbench for reviewing manually labeled ESPectre movement-score exports from Home Assistant.</p>
<section class="panel"><h2>Purpose and Scope</h2>
<p>CSI Lab (v{APP_VERSION}) supports exploratory data-quality review, signal visualization, descriptive statistical inspection, and cross-experiment comparison across offline Home Assistant CSV exports containing between {MIN_SENSORS} and {MAX_SENSORS} <code>sensor.*_movement_score</code> entities and one <code>input_select.*csi_training_location</code> helper.</p>
<p class="note">CSI Lab does <strong>not</strong> perform live monitoring, automated location prediction, occupancy inference, participant identification, machine learning, raw CSI collection, or respiratory estimation.</p>
</section>
<section class="panel"><h2>Statistical Methodology</h2>
<ul>
<li><strong>State-change semantics:</strong> Home Assistant history CSVs record state changes rather than fixed-rate samples. Descriptive metrics summarize the unweighted distribution of recorded state-change events, not time-weighted statistics of a continuous physical signal.</li>
<li><strong>Summary metrics:</strong> Computed from original SQLite rows (never visualization-downsampled points) using Hyndman-Fan Type 7 linear-interpolation percentiles (<code>p10</code>, <code>p25</code>, <code>median</code>, <code>p75</code>, <code>p90</code>), sample standard deviation with Bessel's correction (<code>n − 1</code>, bounded <code>[0, 1/√2]</code> for <code>[0, 1]</code> scores), and <code>[min, max]</code> box-plot whiskers.</li>
<li><strong>Label intervals:</strong> Only explicit closed active intervals <code>[start, end)</code> are summarized; inactive states and trailing unfinished labels are excluded. Manual labels represent experimental annotations, not independently verified ground truth.</li>
<li><strong>Exploratory correlation:</strong> Pairwise Pearson correlation aligns asynchronous streams via non-overlapping 1-second bins (bin arithmetic mean) containing actual measurements from both sensors (minimum {MIN_PAIRED_BINS} paired bins, non-constant variance, binned per visit for location scopes). Cross-sensor correlation requires at least 2 sensors and is unavailable for single-sensor recordings.</li>
<li><strong>Cross-experiment comparison:</strong> Matches sensors strictly by canonical <code>entity_id</code>, reports recording-level summaries separately without pooling raw measurement events, and does not certify experimental independence.</li>
</ul>
</section>
<section class="panel"><h2>Local Storage, Consent, and Privacy</h2>
<ul>
<li>All imported measurements, labels, and optional sensor aliases are stored locally in SQLite with zero external requests, CDNs, or telemetry.</li>
<li>Explicit consent confirmation is required on import. Duplicate byte-identical CSVs redirect to their existing experiment.</li>
<li>Optional sensor aliases in <code>sensor_aliases</code> are keyed globally by canonical <code>entity_id</code> and retained independently when individual experiments are deleted; clear an alias and save to remove it.</li>
<li>Deleting an experiment removes its finalized measurements, labels, provenance metadata, and any associated Home Assistant recording draft or lifecycle rows from the active SQLite database atomically, but is not guaranteed physical erasure from SQLite free pages, filesystem snapshots, or backups.</li>
</ul>
</section>
<section class="panel"><h2>Open-Source License</h2>
<p>CSI Lab is released under the <strong>MIT License</strong>. See <code>LICENSE</code> in the project repository for full terms.</p>
</section>''',
        active_nav='about',
    )


@app.post('/import')
async def import_session(name: str = Form(...), consent: str = Form(''), token: str = Form(...), file: UploadFile = File(...)):
    csrf(token)
    if consent != 'yes' or not name.strip() or len(name) > 100:
        return page('Import rejected', '<h1>Import rejected</h1><p>A name and consent confirmation are required.</p><a href="/">Return</a>', 400)
    blob = await file.read(MAX_BYTES + 1)
    await file.close()
    try:
        samples, label_entity, labels, intervals, invalid, ignored = parse_csv(blob)
    except (ValueError, csv.Error) as err:
        return page('Import rejected', f'<h1>Import rejected</h1><p>{esc(err)}</p><a href="/">Return</a>', 400)
    digest = hashlib.sha256(blob).hexdigest()
    with closing(db()) as conn, conn:
        existing = conn.execute('SELECT id FROM sessions WHERE digest=?', (digest,)).fetchone()
        if existing:
            return RedirectResponse(f'/sessions/{existing[0]}', status_code=303)
        sid = persist_experiment(
            conn,
            name=name,
            digest=digest,
            imported=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
            label_entity=label_entity,
            ordered_samples=samples,
            labels=labels,
            invalid=invalid,
            ignored=ignored,
        )
    return RedirectResponse(f'/sessions/{sid}', status_code=303)


def closed_intervals(labels):
    """Build closed active label intervals from ordered label rows."""
    return [(a['ts'], b['ts'], a['room']) for a, b in zip(labels, labels[1:])
            if a['room'].casefold() not in INACTIVE and b['ts'] > a['ts']]


def downsample_min_max(rows, max_points):
    """Return visualization-only min/max envelope points using actual stored rows."""
    n = len(rows)
    if n <= max_points:
        return [[r['ts'], r['score']] for r in rows], False
    num_buckets = max(1, max_points // 4)
    t0, t1 = rows[0]['ts'], rows[-1]['ts']
    span = t1 - t0
    buckets = {}
    for idx, r in enumerate(rows):
        b = min(num_buckets - 1, int(((r['ts'] - t0) / span) * num_buckets)) if span > 0 else min(num_buckets - 1, (idx * num_buckets) // n)
        score = r['score']
        entry = buckets.get(b)
        if entry is None:
            buckets[b] = [idx, idx, idx, idx, score, score]
        else:
            entry[3] = idx
            if score < entry[4]:
                entry[1] = idx
                entry[4] = score
            if score > entry[5]:
                entry[2] = idx
                entry[5] = score
    chosen = []
    for b in sorted(buckets):
        first_i, min_i, max_i, last_i, _, _ = buckets[b]
        for idx in sorted({first_i, min_i, max_i, last_i}):
            r = rows[idx]
            chosen.append([r['ts'], r['score']])
    return chosen, True


def load_aliases(conn, entities):
    """Fetch optional local aliases keyed by canonical sensor entity ID."""
    if not entities:
        return {}
    placeholders = ','.join('?' for _ in entities)
    rows = conn.execute(f'SELECT entity, alias FROM sensor_aliases WHERE entity IN ({placeholders})', list(entities)).fetchall()
    return {r['entity']: r['alias'] for r in rows}


def compute_session_analysis(conn, sid):
    """Load raw SQLite rows for session sid and run Phase 0.2B descriptive analysis."""
    s = conn.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
    if not s:
        raise HTTPException(404, 'Experiment not found')
    labels_rows = conn.execute('SELECT ts, room FROM labels WHERE session_id=? ORDER BY ts, rowid', (sid,)).fetchall()
    sensor_rows = conn.execute('SELECT entity FROM samples WHERE session_id=? GROUP BY entity ORDER BY entity', (sid,)).fetchall()
    entities = [r['entity'] for r in sensor_rows]
    points_by_entity = {e: [] for e in entities}
    for r in conn.execute('SELECT entity, ts, score FROM samples WHERE session_id=? ORDER BY ts, rowid', (sid,)):
        if r['entity'] in points_by_entity:
            points_by_entity[r['entity']].append((r['ts'], r['score']))
    labels = [(r['ts'], r['room']) for r in labels_rows]
    aliases = load_aliases(conn, entities)

    # Gather time bounds and sensor sets of other stored sessions to detect overlaps
    other_rows = conn.execute('SELECT id, name FROM sessions WHERE id!=?', (sid,)).fetchall()
    other_sessions = []
    if other_rows:
        sample_bounds = defaultdict(list)
        sample_entities = defaultdict(list)
        for r in conn.execute('SELECT session_id, entity, MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM samples WHERE session_id!=? GROUP BY session_id, entity', (sid,)):
            sample_entities[r['session_id']].append(r['entity'])
            if r['min_ts'] is not None:
                sample_bounds[r['session_id']].extend((r['min_ts'], r['max_ts']))
        label_bounds = {}
        for r in conn.execute('SELECT session_id, MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM labels WHERE session_id!=? GROUP BY session_id', (sid,)):
            label_bounds[r['session_id']] = (r['min_ts'], r['max_ts'])
        for r in other_rows:
            oid = r['id']
            b = list(sample_bounds.get(oid, []))
            lb = label_bounds.get(oid)
            if lb and lb[0] is not None:
                b.extend((lb[0], lb[1]))
            other_sessions.append({
                'id': oid,
                'name': r['name'],
                'entities': tuple(sorted(sample_entities.get(oid, []))),
                'start': min(b) if b else None,
                'end': max(b) if b else None,
            })

    return analyze_experiment(
        session_meta={
            'id': s['id'],
            'name': s['name'],
            'imported': s['imported'],
            'label_entity': s['label_entity'],
            'invalid': s['invalid'],
            'ignored': s['ignored'],
        },
        entities=entities,
        points_by_entity=points_by_entity,
        labels=labels,
        aliases=aliases,
        other_sessions=other_sessions,
    ), s


def fmt_opt(val, digits=3):
    return f'{val:.{digits}f}' if val is not None else '—'


def render_diagnostics_html(diag, sensors_meta):
    """Render concise HTML diagnostics distinguishing anomalies, warnings, and info."""
    items = []
    if diag['invalid_records'] > 0:
        items.append(('err', 'Data anomaly', f"Rejected {diag['invalid_records']:,} invalid record(s) from selected entities during CSV import. Ignored {diag['ignored_records']:,} unrelated rows."))
    else:
        items.append(('ok', 'Import parsing', f"0 invalid records among selected entities ({diag['ignored_records']:,} unrelated Home Assistant rows ignored)."))

    cf = diag['carried_forward_initial_label']
    if cf:
        note = 'at or before the first sample' if cf['at_or_before_first_sample'] else 'at export start'
        items.append(('warn', 'Warning', f"Initial active label '{esc(cf['label'])}' at {esc(fmt_time(cf['ts']))} ({note}) may be carried forward from before this recording."))

    ut = diag['unfinished_trailing_label']
    if ut:
        items.append(('warn', 'Warning', f"Trailing active label '{esc(ut['label'])}' starting at {esc(fmt_time(ut['ts']))} has no explicit end transition and is excluded from closed-interval summaries."))

    if diag['label_duplicate_timestamps'] > 0:
        items.append(('warn', 'Warning', f"{diag['label_duplicate_timestamps']} duplicate label timestamp(s) detected; zero-duration transitions are skipped."))

    for s in sensors_meta:
        e = s['entity']
        d = diag['per_sensor'][e]
        ov = s['overall']
        name = esc(s['display_name'])
        span_txt = f"{fmt_time(ov['first_ts'])} → {fmt_time(ov['last_ts'])}" if ov['first_ts'] is not None else 'No readings'
        delta_txt = f"median Δt {d['median_delta_s']:.2f}s" if d['median_delta_s'] is not None else 'single/no reading'
        if d['conflicting_duplicates'] > 0:
            items.append(('err', 'Data anomaly', f"{name} (<code>{esc(e)}</code>): {d['conflicting_duplicates']} timestamp(s) with conflicting values ({d['duplicate_timestamps']} duplicate rows); {ov['count']:,} total records ({span_txt}; {delta_txt})."))
        elif d['duplicate_timestamps'] > 0:
            items.append(('warn', 'Warning', f"{name} (<code>{esc(e)}</code>): {d['duplicate_timestamps']} duplicate timestamp(s) with identical values; {ov['count']:,} total records ({span_txt}; {delta_txt})."))
        else:
            items.append(('ok', 'Sensor stream', f"{name} (<code>{esc(e)}</code>): {ov['count']:,} records, {span_txt} ({delta_txt})."))

        if d['extended_gap_count'] > 0:
            max_gap = max(g['duration_s'] for g in d['extended_gaps'])
            items.append(('warn', 'Warning', f"{name}: {d['extended_gap_count']} extended interval(s) &gt; {EXTENDED_GAP_SECONDS:.0f}s without recorded state changes (longest {max_gap:.1f}s). A lack of state changes is not sufficient evidence of sensor failure."))

    if diag['short_visits']:
        summary = ', '.join(f"{esc(v['label'])} ({v['duration_s']:.1f}s)" for v in diag['short_visits'][:5])
        extra = f" (+{len(diag['short_visits']) - 5} more)" if len(diag['short_visits']) > 5 else ''
        items.append(('warn', 'Warning', f"{len(diag['short_visits'])} very short closed visit(s) (&lt; {SHORT_VISIT_SECONDS:.0f}s): {summary}{extra}."))

    if diag['incomplete_visits']:
        by_e = {s['entity']: s['display_name'] for s in sensors_meta}
        summary = ', '.join(
            f"{esc(v['label'])} (missing {', '.join(esc(by_e.get(m, m)) for m in v['missing_sensors'])})"
            for v in diag['incomplete_visits'][:4]
        )
        extra = f" (+{len(diag['incomplete_visits']) - 4} more)" if len(diag['incomplete_visits']) > 4 else ''
        items.append(('warn', 'Warning', f"{len(diag['incomplete_visits'])} closed visit(s) missing measurements from one or more sensors: {summary}{extra}."))

    if diag['low_repeat_locations']:
        single_locs = [esc(l['label']) for l in diag['low_repeat_locations'] if l['is_single_visit']]
        low_samp = [f"{esc(l['label'])} (&lt;{MIN_LOCATION_SAMPLES} samples)" for l in diag['low_repeat_locations'] if not l['is_single_visit'] and l['low_sample_sensors']]
        parts = []
        if single_locs:
            parts.append(f"single visit only (&lt;{MIN_REPEAT_VISITS} visits): {', '.join(single_locs)}")
        if low_samp:
            parts.append(f"low sample count: {', '.join(low_samp)}")
        items.append(('warn', 'Warning', f"Locations with insufficient repeat observations: {'; '.join(parts)}."))

    if diag['overlapping_sessions']:
        ov_txt = '; '.join(f'<a href="/sessions/{o["id"]}">{esc(o["name"])}</a> ({o["overlap_seconds"]:.1f}s overlap)' for o in diag['overlapping_sessions'])
        items.append(('warn', 'Warning', f"Potentially overlapping experiment time range(s) with matching sensor configuration: {ov_txt}. Overlapping exports must not be treated as independent experimental evidence; conversely, non-overlapping exports alone do not establish experimental independence."))
    else:
        items.append(('ok', 'Time-range check', f'No overlapping imported experiments detected for this {len(sensors_meta)}-sensor configuration. Non-overlapping exports alone do not establish experimental independence.'))

    html_items = ''.join(
        f'<div class="diag-item {"warn" if sev == "warn" else ("err" if sev == "err" else "")}"><span class="badge {"warn" if sev == "warn" else ("err" if sev == "err" else "")}">{esc(label)}</span>{msg}</div>'
        for sev, label, msg in items
    )
    return (
        f'<section class="panel" id="diagnostics-panel"><h2>Experimental data-quality diagnostics</h2>'
        f'<p class="muted">Transparent checks using documented thresholds (extended state-change gap &gt; {EXTENDED_GAP_SECONDS:.0f}s, short visit &lt; {SHORT_VISIT_SECONDS:.0f}s, repeat visits &ge; {MIN_REPEAT_VISITS}, location samples &ge; {MIN_LOCATION_SAMPLES}). Warnings reflect export/sampling caveats rather than proven sensor failure; no composite quality score is assigned.</p>'
        f'<div class="diag-list">{html_items}</div></section>'
    )


def render_visits_html(analysis):
    """Render grouped visit-level comparison with expandable per-visit statistics."""
    sensors_meta = analysis['sensors']
    visits_by_loc = defaultdict(list)
    for v in analysis['visits']:
        visits_by_loc[v['label']].append(v)

    if not analysis['locations']:
        return '<section class="panel" id="visits-panel"><h2>Visit-level comparison</h2><p class="muted">No closed manually labeled visits.</p></section>'

    blocks = []
    for loc in analysis['locations']:
        label = loc['label']
        loc_visits = visits_by_loc[label]
        if loc['is_single_visit']:
            var_badge = '<span class="badge warn">Single visit only — no within-experiment repeat variability</span>'
            var_html = ''
        else:
            var_badge = f'<span class="badge">{loc["visit_count"]} visits in this export</span>'
            var_rows = []
            for s in sensors_meta:
                v_info = loc['across_visit_variability'][s['entity']]
                mean_rng = f"{fmt_opt(v_info['mean_min'])} – {fmt_opt(v_info['mean_max'])}" if v_info['mean_min'] is not None else '—'
                med_rng = f"{fmt_opt(v_info['median_min'])} – {fmt_opt(v_info['median_max'])}" if v_info['median_min'] is not None else '—'
                var_rows.append(
                    f'<tr><td>{esc(s["display_name"])}</td>'
                    f'<td class="num">{v_info["contributing_visits"]} / {loc["visit_count"]}</td>'
                    f'<td class="num">{mean_rng}</td>'
                    f'<td class="num">{fmt_opt(v_info["mean_std"])}</td>'
                    f'<td class="num">{med_rng}</td></tr>'
                )
            var_html = (
                '<div class="scroll"><table><thead><tr><th>Sensor</th><th class="num">Visits w/ data</th>'
                '<th class="num">Visit mean range</th><th class="num">SD of visit means</th><th class="num">Visit median range</th></tr></thead>'
                f'<tbody>{"".join(var_rows)}</tbody></table></div>'
            )

        visit_rows = []
        for v in loc_visits:
            per_sensor_cells = []
            for s in sensors_meta:
                st = v['sensors'][s['entity']]
                if st['count'] == 0:
                    per_sensor_cells.append('<td class="num muted">0 (no data)</td>')
                else:
                    per_sensor_cells.append(
                        f'<td class="num">{st["count"]:,} · μ={fmt_opt(st["mean"])} · med={fmt_opt(st["median"])}'
                        f'<br><small>σ={fmt_opt(st["std"])} · [{fmt_opt(st["min"])}, {fmt_opt(st["max"])}] · IQR={fmt_opt(st["iqr"])}</small></td>'
                    )
            miss_note = ' <span class="badge warn">Incomplete</span>' if v['missing_sensors'] else ''
            visit_rows.append(
                f'<tr><td>#{v["visit_index"]}{miss_note}</td><td>{esc(fmt_time(v["start"]))}</td>'
                f'<td class="num">{v["duration_s"]:.1f}s</td>{"".join(per_sensor_cells)}</tr>'
            )
        sensor_ths = ''.join(f'<th class="num">{esc(s["display_name"])}</th>' for s in sensors_meta)
        blocks.append(
            f'<div class="visit-group"><div class="visit-group-hdr"><strong>{esc(label)}</strong>'
            f'<div>{var_badge} <span class="muted">Total duration: {loc["total_duration_s"]:.1f}s</span></div></div>'
            f'{var_html}'
            f'<details class="visit-details"><summary>Inspect {len(loc_visits)} individual visit(s)</summary>'
            f'<div class="scroll"><table><thead><tr><th>Visit</th><th>Start</th><th class="num">Duration</th>{sensor_ths}</tr></thead>'
            f'<tbody>{"".join(visit_rows)}</tbody></table></div></details></div>'
        )

    return (
        '<section class="panel" id="visits-panel"><h2>Visit-level comparison</h2>'
        '<p class="muted">Closed intervals [start, end) grouped by manually supplied location label. '
        'Repeated visits within one experiment are consecutive annotations from a single export, not independently validated repeatability across independent sessions.</p>'
        f'{"".join(blocks)}</section>'
    )


@app.get('/sessions/{sid}/timeline')
def session_timeline(sid: int, start: float | None = None, end: float | None = None, max_points: int = MAX_TIMELINE_POINTS_PER_SENSOR):
    if start is not None and not math.isfinite(start):
        raise HTTPException(400, 'Invalid start timestamp.')
    if end is not None and not math.isfinite(end):
        raise HTTPException(400, 'Invalid end timestamp.')
    if start is not None and end is not None and start > end:
        raise HTTPException(400, 'start must not exceed end.')
    max_points = max(MIN_TIMELINE_POINTS_PER_SENSOR, min(20000, max_points))
    with closing(db()) as conn:
        s = conn.execute('SELECT id, name, label_entity FROM sessions WHERE id=?', (sid,)).fetchone()
        if not s:
            raise HTTPException(404, 'Experiment not found')
        labels = conn.execute('SELECT ts, room FROM labels WHERE session_id=? ORDER BY ts, rowid', (sid,)).fetchall()
        sensors = conn.execute('SELECT entity, COUNT(*) AS n, MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM samples WHERE session_id=? GROUP BY entity ORDER BY entity', (sid,)).fetchall()
        sensor_count = len(sensors)
        aggregate_per_sensor = max(MIN_TIMELINE_POINTS_PER_SENSOR, MAX_TIMELINE_TOTAL_POINTS // max(1, sensor_count))
        effective_max_points = min(max_points, aggregate_per_sensor)
        aliases = load_aliases(conn, [r['entity'] for r in sensors])
        bounds = [r['ts'] for r in labels] + [r['min_ts'] for r in sensors if r['min_ts'] is not None] + [r['max_ts'] for r in sensors if r['max_ts'] is not None]
        domain_start = min(bounds) if bounds else None
        domain_end = max(bounds) if bounds else None
        series = []
        for idx, sensor in enumerate(sensors, 1):
            clauses = ['session_id=?', 'entity=?']
            params = [sid, sensor['entity']]
            if start is not None:
                clauses.append('ts>=?')
                params.append(start)
            if end is not None:
                clauses.append('ts<=?')
                params.append(end)
            rows = conn.execute(f'SELECT ts, score FROM samples WHERE {" AND ".join(clauses)} ORDER BY ts, rowid', params).fetchall()
            points, is_ds = downsample_min_max(rows, effective_max_points)
            alias = aliases.get(sensor['entity'])
            series.append({
                'node': idx,
                'entity': sensor['entity'],
                'alias': alias,
                'display_name': alias or f'Node {idx}',
                'total_samples': sensor['n'],
                'window_samples': len(rows),
                'displayed_samples': len(points),
                'downsampled': is_ds,
                'points': points,
            })
    label_events = [{'ts': r['ts'], 'label': r['room'], 'active': r['room'].casefold() not in INACTIVE} for r in labels]
    segments = [
        {'start': a['ts'], 'end': b['ts'], 'label': a['room'], 'active': a['room'].casefold() not in INACTIVE, 'closed': True}
        for a, b in zip(labels, labels[1:]) if b['ts'] > a['ts']
    ]
    if labels:
        last = labels[-1]
        segments.append({'start': last['ts'], 'end': None, 'label': last['room'], 'active': last['room'].casefold() not in INACTIVE, 'closed': False})
    intervals = [{'start': a, 'end': b, 'label': room} for a, b, room in closed_intervals(labels)]
    open_label = {'start': labels[-1]['ts'], 'end': None, 'label': labels[-1]['room']} if (labels and labels[-1]['room'].casefold() not in INACTIVE) else None
    downsampled = any(item['downsampled'] for item in series)
    return {
        'session_id': s['id'],
        'name': s['name'],
        'label_entity': s['label_entity'],
        'sensor_count': sensor_count,
        'domain_start': domain_start,
        'domain_end': domain_end,
        'window_start': start if start is not None else domain_start,
        'window_end': end if end is not None else domain_end,
        'downsampled': downsampled,
        'downsampling_method': 'min_max_envelope' if downsampled else None,
        'total_samples': sum(item['total_samples'] for item in series),
        'displayed_samples': sum(item['displayed_samples'] for item in series),
        'max_points_per_sensor': effective_max_points,
        'requested_max_points_per_sensor': max_points,
        'max_total_points': MAX_TIMELINE_TOTAL_POINTS,
        'adaptive_budget_applied': effective_max_points < max_points,
        'series': series,
        'closed_intervals': intervals,
        'open_label': open_label,
        'segments': segments,
        'label_events': label_events,
    }


@app.get('/sessions/{sid}/analysis')
def session_analysis(sid: int):
    with closing(db()) as conn:
        analysis, _ = compute_session_analysis(conn, sid)
    return analysis


@app.post('/sessions/{sid}/aliases')
async def update_aliases(sid: int, request: Request):
    form = await request.form()
    csrf(str(form.get('token', '')))
    with closing(db()) as conn, conn:
        s = conn.execute('SELECT id FROM sessions WHERE id=?', (sid,)).fetchone()
        if not s:
            raise HTTPException(404, 'Experiment not found')
        allowed = {r['entity'] for r in conn.execute('SELECT DISTINCT entity FROM samples WHERE session_id=?', (sid,)).fetchall()}
        updates = []
        for idx in range(1, len(allowed) + 1):
            entity = str(form.get(f'entity_{idx}', '')).strip()
            if not entity:
                continue
            if entity not in allowed:
                raise HTTPException(400, 'Invalid sensor entity for this experiment.')
            alias = str(form.get(f'alias_{idx}', '')).strip()
            if any(ord(c) < 32 or ord(c) == 127 for c in alias):
                raise HTTPException(400, 'Sensor alias contains invalid control characters.')
            if len(alias) > MAX_ALIAS_LENGTH:
                raise HTTPException(400, f'Sensor alias must be at most {MAX_ALIAS_LENGTH} characters.')
            updates.append((entity, alias))
        now_str = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        for entity, alias in updates:
            if alias:
                conn.execute(
                    'INSERT INTO sensor_aliases(entity, alias, updated) VALUES(?,?,?) '
                    'ON CONFLICT(entity) DO UPDATE SET alias=excluded.alias, updated=excluded.updated',
                    (entity, alias, now_str),
                )
            else:
                conn.execute('DELETE FROM sensor_aliases WHERE entity=?', (entity,))
    return RedirectResponse(f'/sessions/{sid}', status_code=303)


SESSION_TABS = (
    ('overview', 'Overview'),
    ('timeline', 'Timeline'),
    ('analysis', 'Analysis'),
    ('visits', 'Visits'),
    ('diagnostics', 'Diagnostics'),
    ('settings', 'Settings'),
)


def parse_compare_ids(raw_ids):
    """Parse and deduplicate experiment IDs from repeated or comma-separated query params."""
    parsed = []
    seen = set()
    for token in raw_ids:
        for part in str(token).split(','):
            part = part.strip()
            if not part:
                continue
            try:
                sid = int(part)
            except ValueError as exc:
                raise HTTPException(400, f'Invalid experiment ID: {part}') from exc
            if sid <= 0:
                raise HTTPException(400, f'Invalid experiment ID: {part}')
            if sid not in seen:
                seen.add(sid)
                parsed.append(sid)
    return parsed


def load_comparison(conn, sids):
    """Validate selection bounds and compute cross-experiment comparison."""
    if len(sids) < MIN_COMPARE_SESSIONS or len(sids) > MAX_COMPARE_SESSIONS:
        raise HTTPException(400, f'Select between {MIN_COMPARE_SESSIONS} and {MAX_COMPARE_SESSIONS} distinct experiments to compare.')
    analyses = []
    for sid in sids:
        analysis, _ = compute_session_analysis(conn, sid)
        analyses.append(analysis)
    return compare_experiments(analyses)


@app.get('/compare/data')
def compare_data(ids: list[str] = Query(default=[])):
    sids = parse_compare_ids(ids)
    with closing(db()) as conn:
        return load_comparison(conn, sids)


@app.get('/compare', response_class=HTMLResponse)
def compare_page(ids: list[str] = Query(default=[])):
    with closing(db()) as conn:
        all_rows = conn.execute(
            'SELECT s.id, s.name, s.imported, '
            '(SELECT COUNT(*) FROM samples WHERE session_id=s.id) AS n, '
            '(SELECT COUNT(*) FROM labels WHERE session_id=s.id) AS l, '
            '(SELECT COUNT(DISTINCT entity) FROM samples WHERE session_id=s.id) AS sc '
            'FROM sessions s ORDER BY id DESC'
        ).fetchall()

        selected_sids = []
        error_msg = None
        comparison = None
        if ids:
            try:
                selected_sids = parse_compare_ids(ids)
                comparison = load_comparison(conn, selected_sids)
            except HTTPException as exc:
                error_msg = exc.detail

    selected_set = set(selected_sids)
    if not all_rows:
        picker_html = '<p class="muted">No experiments imported yet. <a href="/">Import experiments</a> first to compare them.</p>'
    else:
        checks = ''.join(
            f'<label class="cmp-item"><input type="checkbox" name="ids" value="{r["id"]}"{" checked" if r["id"] in selected_set else ""}>'
            f'<span class="cmp-item-meta"><strong>{esc(r["name"])}</strong>'
            f'<span class="muted">{esc(r["imported"])} · {r["sc"]} sensor{"s" if r["sc"] != 1 else ""} · {r["n"]:,} measurements · {r["l"]:,} labels</span></span></label>'
            for r in all_rows
        )
        picker_html = (
            f'<form action="/compare" method="get">'
            f'<p class="muted">Select between {MIN_COMPARE_SESSIONS} and {MAX_COMPARE_SESSIONS} experiments for side-by-side offline comparison.</p>'
            f'<div class="cmp-grid">{checks}</div>'
            f'<button type="submit">Compare selected experiments</button></form>'
        )

    banner = ''
    if error_msg:
        banner = f'<div class="diag-item err"><span class="badge err">Selection error</span>{esc(error_msg)}</div>'
    elif not ids:
        if len(all_rows) < MIN_COMPARE_SESSIONS:
            banner = f'<p class="note">Import at least {MIN_COMPARE_SESSIONS} experiments to run a cross-experiment comparison.</p>'
        else:
            banner = f'<p class="note">Choose {MIN_COMPARE_SESSIONS} to {MAX_COMPARE_SESSIONS} experiments above and click <strong>Compare selected experiments</strong>.</p>'

    results_html = ''
    scripts = ''
    if comparison:
        summary_row_list = []
        for s in comparison['summaries']:
            overlap_badge = (
                f'<br><span class="badge warn">Overlaps: {esc(", ".join(s["overlapping_names"]))}</span>'
                if s['overlapping_names'] else ''
            )
            start_txt = esc(fmt_time(s['domain_start'])) if s['domain_start'] is not None else '—'
            end_txt = esc(fmt_time(s['domain_end'])) if s['domain_end'] is not None else '—'
            sensors_col = (
                f'<div><span class="badge">{s["sensor_count"]} sensor{"s" if s["sensor_count"] != 1 else ""}</span></div>'
                + '<br>'.join(
                    f'<code>{esc(se["entity"])}</code>' + (f' ({esc(se["alias"])})' if se['alias'] else '')
                    for se in s['sensors']
                )
            )
            summary_row_list.append(
                f'<tr><td><a href="/sessions/{s["session_id"]}">{esc(s["name"])}</a>{overlap_badge}</td>'
                f'<td>{start_txt}<br>→ {end_txt}</td>'
                f'<td class="num">{s["total_samples"]:,}</td>'
                f'<td class="num">{s["location_count"]}</td>'
                f'<td class="num">{s["closed_visit_count"]}</td>'
                f'<td class="num">{s["total_labeled_duration_s"]:.1f}s</td>'
                f'<td>{sensors_col}</td>'
                f'<td class="num">{s["invalid_records"]:,} / {s["ignored_records"]:,}</td></tr>'
            )
        summary_rows = ''.join(summary_row_list)

        rd = comparison['repeatability_diagnostics']
        diag_items = []
        if rd['matching_sensors']:
            canon_codes = ', '.join(f'<code>{esc(c["entity"])}</code>' for c in comparison['canonical_sensors'])
            n_canon = len(comparison['canonical_sensors'])
            diag_items.append(('ok', 'Sensor configuration', f'All selected experiments share the same {n_canon} canonical sensor entity ID{"s" if n_canon != 1 else ""}: {canon_codes}.'))
        else:
            cfg_desc = '; '.join(
                f"{', '.join(esc(s['name']) for s in cfg['sessions'])} → [{', '.join(f'<code>{esc(e)}</code>' for e in cfg['entities'])}]"
                for cfg in rd['distinct_configurations']
            )
            diag_items.append(('warn', 'Different sensors', f"Experiments use different canonical sensor configurations ({cfg_desc}). Per-sensor cross-experiment comparisons are disabled rather than equating different sensors."))

        if rd['overlapping_pairs']:
            ov_list = '; '.join(
                f"{esc(p['session_a']['name'])} &amp; {esc(p['session_b']['name'])} ({p['overlap_seconds']:.1f}s overlap)"
                for p in rd['overlapping_pairs']
            )
            diag_items.append(('warn', 'Overlapping ranges', f"Potentially overlapping recording time ranges detected: {ov_list}. Overlapping exports must not contribute to claims of independent repeatability."))
        else:
            diag_items.append(('ok', 'Time-range check', 'No overlapping recording time ranges detected among selected experiments. Non-overlapping timestamps alone do not prove experimental independence.'))

        if rd['single_recording_locations']:
            singles = ', '.join(f"{esc(item['label'])} ({esc(item['recording']['name'])})" for item in rd['single_recording_locations'])
            diag_items.append(('warn', 'Single-recording locations', f"Locations appearing in only one selected recording: {singles}."))

        if rd['multi_recording_locations']:
            multis = ', '.join(f"{esc(item['label'])} ({item['recording_count']}/{len(comparison['summaries'])} recordings)" for item in rd['multi_recording_locations'])
            diag_items.append(('ok', 'Multi-recording locations', f"Locations appearing in multiple selected recordings: {multis}."))

        if rd['duration_and_coverage']:
            dur_txt = '; '.join(
                f"{esc(d['label'])}: duration {d['min_duration_s']:.1f}s–{d['max_duration_s']:.1f}s, visits {d['min_visits']}–{d['max_visits']}"
                for d in rd['duration_and_coverage']
            )
            diag_items.append(('ok', 'Coverage variation', f"Label duration and visit-count ranges across recordings: {dur_txt}."))

        if rd['missing_sensor_observations']:
            miss_txt = '; '.join(
                f"{esc(m['session_name'])} · {esc(m['location'])} (<code>{esc(m['entity'])}</code>)"
                for m in rd['missing_sensor_observations'][:6]
            )
            extra = f" (+{len(rd['missing_sensor_observations']) - 6} more)" if len(rd['missing_sensor_observations']) > 6 else ''
            diag_items.append(('warn', 'Missing observations', f"Zero measurements recorded for a sensor in a labeled location: {miss_txt}{extra}."))

        if rd['short_and_unfinished_issues']:
            issue_txt = '; '.join(
                f"{esc(it['session_name'])} ("
                + ', '.join(
                    p for p in [
                        f"{it['short_visit_count']} short" if it['short_visit_count'] else '',
                        f"{it['incomplete_visit_count']} incomplete" if it['incomplete_visit_count'] else '',
                        'carried-forward initial label' if it['has_carried_forward_initial'] else '',
                        'unfinished trailing label' if it['has_unfinished_trailing'] else '',
                    ] if p
                )
                + ')'
                for it in rd['short_and_unfinished_issues']
            )
            diag_items.append(('warn', 'Label & visit caveats', f"Recordings with short/incomplete visits or open boundary labels: {issue_txt}."))

        diag_html = ''.join(
            f'<div class="diag-item {"warn" if sev == "warn" else ""}">'
            f'<span class="badge {"warn" if sev == "warn" else ""}">{esc(badge)}</span>{msg}</div>'
            for sev, badge, msg in diag_items
        )
        ids_csv = ','.join(str(sid) for sid in comparison['session_ids'])

        results_html = f'''
<section class="panel"><h2>Comparison summary</h2>
<p class="muted">Sensors are matched strictly by canonical <code>entity_id</code> (never by alias or positional node index). Counts reflect recorded state changes rather than fixed-rate samples.</p>
<div class="scroll"><table><thead><tr><th>Experiment</th><th>Recording date range (UTC)</th><th class="num">Measurements</th><th class="num">Locations</th><th class="num">Closed visits</th><th class="num">Labeled duration</th><th>Canonical sensors</th><th class="num">Invalid / Ignored</th></tr></thead><tbody>{summary_rows}</tbody></table></div>
</section>
<section class="panel"><h2>Comparative descriptive analysis</h2>
<p class="muted">Recording-level summaries are shown separately (equal weight per recording; raw measurement events are never pooled across recordings). Exploratory descriptive evidence only.</p>
<div id="compare-interactive" data-session-ids="{esc(ids_csv)}"><p class="muted">Loading comparative charts…</p></div>
</section>
<section class="panel"><h2>Experimental repeatability diagnostics</h2>
<p class="muted">Exploratory assessment of coverage, configuration parity, overlaps, and boundary caveats. CSI Lab does not certify experimental independence, rank locations, calculate localization accuracy, or compute a composite reliability score.</p>
<div class="diag-list">{diag_html}</div>
</section>'''
        scripts = '<script src="/static/palette.js" defer></script><script src="/static/compare.js" defer></script>'

    return page(
        'Compare experiments',
        f'''<h1>Cross-experiment comparison</h1>
<p class="muted">Compare two to five imported Home Assistant recordings offline. Sensors are aligned by canonical entity ID and recording-level results are kept separate.</p>
<section class="panel"><h2>Select experiments ({MIN_COMPARE_SESSIONS}–{MAX_COMPARE_SESSIONS})</h2>{picker_html}</section>
{banner}{results_html}''',
        scripts=scripts,
        active_nav='compare',
    )


@app.get('/sessions/{sid}', response_class=HTMLResponse)
def session(sid: int, tab: str = 'overview'):
    valid_tab_keys = {k for k, _ in SESSION_TABS}
    active_tab = tab if tab in valid_tab_keys else 'overview'
    with closing(db()) as conn:
        analysis, s = compute_session_analysis(conn, sid)
        meta = conn.execute('SELECT * FROM session_metadata WHERE session_id = ?', (sid,)).fetchone()
    sensors_meta = analysis['sensors']
    locations = analysis['locations']
    visits = analysis['visits']
    diag = analysis['diagnostics']

    nodes = ''.join(
        f'<tr><td><strong>{esc(r["display_name"])}</strong> <small class="muted">(Node {r["node"]})</small><br><code>{esc(r["entity"])}</code></td>'
        f'<td class="num">{r["overall"]["count"]:,}</td>'
        f'<td>{esc(fmt_time(r["overall"]["first_ts"])) if r["overall"]["first_ts"] is not None else "—"}</td>'
        f'<td>{esc(fmt_time(r["overall"]["last_ts"])) if r["overall"]["last_ts"] is not None else "—"}</td>'
        f'<td class="num">{fmt_opt(r["overall"]["mean"])}</td>'
        f'<td class="num">{fmt_opt(r["overall"]["median"])}</td>'
        f'<td class="num">{fmt_opt(r["overall"]["std"])}</td></tr>'
        for r in sensors_meta
    )
    alias_fields = ''.join(
        f'<div class="alias-field"><label for="alias_{r["node"]}">Node {r["node"]} (<code>{esc(r["entity"])}</code>)</label>'
        f'<input type="hidden" name="entity_{r["node"]}" value="{esc(r["entity"])}">'
        f'<input id="alias_{r["node"]}" name="alias_{r["node"]}" type="text" maxlength="{MAX_ALIAS_LENGTH}" value="{esc(r["alias"] or "")}" placeholder="Node {r["node"]}"></div>'
        for r in sensors_meta
    )
    room_rows = ''.join(
        f'<tr><td>{esc(loc["label"])}</td><td class="num">{loc["visit_count"]}</td><td class="num">{loc["total_duration_s"]:.1f}s</td>'
        + ''.join(f'<td class="num">{loc["sensors"][sr["entity"]]["count"]:,}</td>' for sr in sensors_meta)
        + '</tr>'
        for loc in locations
    )
    headings = ''.join(f'<th class="num">{esc(r["display_name"])}</th>' for r in sensors_meta)
    open_label = diag['unfinished_trailing_label'] is not None
    warning = '<p class="note">The final active label has no explicit end and is excluded from duration summaries.</p>' if open_label else ''

    # Concise Overview quality summary counts
    warn_count = (
        int(diag['carried_forward_initial_label'] is not None)
        + int(diag['unfinished_trailing_label'] is not None)
        + int(diag['label_duplicate_timestamps'] > 0)
        + sum(1 for d in diag['per_sensor'].values() if d['extended_gap_count'] > 0)
        + sum(1 for d in diag['per_sensor'].values() if d['duplicate_timestamps'] > 0 and d['conflicting_duplicates'] == 0)
        + int(bool(diag['short_visits']))
        + int(bool(diag['incomplete_visits']))
        + int(bool(diag['low_repeat_locations']))
        + int(bool(diag['overlapping_sessions']))
    )
    anom_count = int(diag['invalid_records'] > 0) + sum(
        1 for d in diag['per_sensor'].values() if d['conflicting_duplicates'] > 0
    )
    overview_quality = (
        f'<section class="panel"><h2>Data-quality summary</h2>'
        f'<p>Detected <strong>{anom_count}</strong> data anomaly flag(s) and <strong>{warn_count}</strong> sampling/label warning(s) '
        f'(invalid selected CSV rows: {s["invalid"]:,}; unrelated ignored rows: {s["ignored"]:,}). '
        f'<button type="button" class="tl-btn" data-goto-tab="diagnostics">Open Diagnostics tab →</button></p></section>'
    )

    sensor_coverage_section = (
        f'<section class="panel" id="sensors-panel"><h2>Sensor coverage</h2>'
        f'<p class="muted">Invalid selected records: {s["invalid"]:,} · Ignored unrelated records: {s["ignored"]:,}. Percentiles and standard deviation are computed from original SQLite measurements (event-weighted across recorded state changes, not time-weighted continuous signals).</p>'
        f'<div class="scroll"><table><thead><tr><th>Sensor</th><th class="num">Records</th><th>First reading</th><th>Last reading</th><th class="num">Mean</th><th class="num">Median</th><th class="num">SD</th></tr></thead><tbody>{nodes}</tbody></table></div></section>'
    )
    no_visits_row = f'<tr><td colspan="{3 + len(sensors_meta)}">No closed labeled visits.</td></tr>'
    location_coverage_section = (
        f'<section class="panel"><h2>Location coverage</h2>'
        f'<p class="muted">Only closed manual label intervals are included. Columns show recorded measurements within those intervals.</p>'
        f'<div class="scroll"><table><thead><tr><th>Location</th><th class="num">Visits</th><th class="num">Duration</th>{headings}</tr></thead>'
        f'<tbody>{room_rows or no_visits_row}</tbody></table></div></section>'
    )

    timeline_section = f'''<section class="panel" id="timeline-panel" data-session-id="{sid}"><h2>Signal timeline</h2><p class="muted">Processed Home Assistant movement scores (0–1, not raw CSI). Scroll or pinch to zoom, drag to pan, and hover or tap to inspect recorded state-change timestamps. Labels reflect manual experimental annotations rather than independently verified ground truth.</p><div class="tl-controls"><div class="tl-btn-group"><button type="button" class="tl-btn" id="tl-zoom-in" title="Zoom in (+)">Zoom in +</button><button type="button" class="tl-btn" id="tl-zoom-out" title="Zoom out (-)">Zoom out −</button><button type="button" class="tl-btn" id="tl-pan-left" title="Pan left (Left Arrow)">← Pan</button><button type="button" class="tl-btn" id="tl-pan-right" title="Pan right (Right Arrow)">Pan →</button><button type="button" class="tl-btn" id="tl-reset" title="Reset zoom (0)">Reset zoom</button><button type="button" class="tl-btn" id="tl-show-all">Show all</button><button type="button" class="tl-btn" id="tl-hide-all">Hide all</button></div><span class="tl-range" id="timeline-range"></span></div><div class="tl-legend" id="timeline-legend"></div><p class="note timeline-status" id="timeline-status">Loading timeline data…</p><div class="tl-wrap" id="timeline-wrap"><canvas id="timeline-canvas" tabindex="0" aria-label="Interactive movement score timeline"></canvas><div class="tl-tooltip" id="timeline-tooltip" hidden></div></div><p class="muted"><small>Gaps show intervals with no recorded state changes (steady state or unrecorded interval), not proven sensor failure. Missing measurements are not interpolated.</small></p></section>'''

    profiles_section = '<section class="panel" id="profiles-panel"><h2>Location signal profiles</h2><p class="muted">Descriptive distributions over recorded state-change events (not uniformly sampled or time-weighted statistics of a continuous signal). Higher movement scores do not establish physical proximity.</p><div id="profiles-root"><p class="muted">Loading location profiles…</p></div></section>'
    distribution_section = '<section class="panel" id="distribution-panel"><h2>Sensor distribution comparison</h2><p class="muted">Compare per-sensor score spread within the full experiment or a selected closed manual label interval. Values summarize recorded state-change events rather than time-weighted continuous signals. Boxes show 25th–75th percentiles with median; whiskers extend to observed minimum and maximum (no outlier clipping). Percentiles use Hyndman-Fan Type 7 linear interpolation; standard deviation uses sample n−1 (maximum 1/√2 ≈ 0.707 for [0, 1] values).</p><div id="distribution-root"><p class="muted">Loading sensor distributions…</p></div></section>'
    correlation_section = f'<section class="panel" id="correlation-panel"><h2>Exploratory sensor correlation</h2><p class="muted">Pairwise Pearson correlation over non-overlapping 1-second bins (bin arithmetic mean) containing actual recorded measurements from both sensors. No zero-filling, carry-forward, or interpolation. Requires at least {MIN_PAIRED_BINS} paired bins and non-constant values. Correlation is descriptive only and does not establish causation, proximity, or localization accuracy.</p><div id="correlation-root"><p class="muted">Loading correlation matrix…</p></div></section>'
    diagnostics_section = render_diagnostics_html(diag, sensors_meta)
    visits_section = render_visits_html(analysis)

    node_fallback_range = f'Node 1–{len(sensors_meta)}' if len(sensors_meta) > 1 else 'Node 1'
    settings_section = (
        f'<section class="panel"><h2>Optional local sensor aliases</h2>'
        f'<p class="muted">Aliases are stored locally and globally keyed by canonical entity ID in SQLite (<code>sensor_aliases</code>), apply across experiments sharing those entity IDs, and are retained independently when individual experiments are deleted. Clear an alias field and save to remove it and fall back to {node_fallback_range}.</p>'
        f'<form action="/sessions/{sid}/aliases" method="post"><input type="hidden" name="token" value="{CSRF}"><div class="alias-grid">{alias_fields}</div><button type="submit">Save aliases</button></form></section>'
        f'<section class="panel"><h2>Data retention</h2>'
        f'<p class="muted">Measurements and labels are stored locally in SQLite without keeping raw CSV files or duplicate draft copies after finalization. Deleting an experiment logically removes its rows, provenance metadata, and any associated recording rows from the active SQLite database atomically, while canonical sensor aliases in <code>sensor_aliases</code> and saved Home Assistant configuration persist. Logical SQLite deletion does not guarantee physical erasure (SQLite free pages, backups, or filesystem snapshots may retain previously deleted bytes).</p></section>'
        f'<section class="panel"><h2>Delete experiment</h2><p>Remove this experiment and its stored measurements and labels from the active database.</p><form action="/sessions/{sid}/delete" method="post"><input type="hidden" name="token" value="{CSRF}"><label class="check"><input type="checkbox" name="confirm" value="yes" required> Confirm deletion</label><button class="danger">Delete experiment</button></form></section>'
    )

    tab_buttons = ''.join(
        f'<button type="button" role="tab" id="tab-{k}" data-tab="{k}" aria-controls="panel-{k}" '
        f'aria-selected="{"true" if k == active_tab else "false"}" tabindex="{"0" if k == active_tab else "-1"}">{label}</button>'
        for k, label in SESSION_TABS
    )
    panels_html = ''.join([
        f'<div role="tabpanel" id="panel-overview" data-tab-panel="overview" aria-labelledby="tab-overview"{" hidden" if active_tab != "overview" else ""}>{overview_quality}{sensor_coverage_section}{location_coverage_section}</div>',
        f'<div role="tabpanel" id="panel-timeline" data-tab-panel="timeline" aria-labelledby="tab-timeline"{" hidden" if active_tab != "timeline" else ""}>{timeline_section}</div>',
        f'<div role="tabpanel" id="panel-analysis" data-tab-panel="analysis" aria-labelledby="tab-analysis"{" hidden" if active_tab != "analysis" else ""}>{profiles_section}{distribution_section}{correlation_section}</div>',
        f'<div role="tabpanel" id="panel-visits" data-tab-panel="visits" aria-labelledby="tab-visits"{" hidden" if active_tab != "visits" else ""}>{visits_section}</div>',
        f'<div role="tabpanel" id="panel-diagnostics" data-tab-panel="diagnostics" aria-labelledby="tab-diagnostics"{" hidden" if active_tab != "diagnostics" else ""}>{diagnostics_section}</div>',
        f'<div role="tabpanel" id="panel-settings" data-tab-panel="settings" aria-labelledby="tab-settings"{" hidden" if active_tab != "settings" else ""}>{settings_section}</div>',
    ])

    provenance_html = ''
    if meta and meta['source'] == 'home_assistant_recording':
        provenance_html = (
            f'<div class="diag-item ok"><span class="badge ok">Direct HA recording</span>'
            f'Recorded directly from Home Assistant (<code>{esc(meta["connection_identity"] or "")}</code>). '
            f'Started {esc(meta["started_at"] or "—")} · Stopped {esc(meta["stopped_at"] or "—")} · '
            f'Reason: <code>{esc(meta["stop_reason"] or "—")}</code> · '
            f'Consent confirmed: {esc(meta["consent_confirmed_at"] or "—")} · '
            f'Unavailable events: {meta["unavailable_events"]} · Duplicate events: {meta["duplicate_events"]} · '
            f'Out-of-order events: {meta["out_of_order_events"]}.</div>'
        )

    return page(
        s['name'],
        f'''<a href="/">← Experiments</a><h1>{esc(s['name'])}</h1><p class="muted">Imported {esc(s['imported'])} · Labels: <code>{esc(s['label_entity'])}</code></p>{provenance_html}'''
        f'''<div class="metrics"><div class="metric"><span class="muted">Sensors</span><strong>{len(sensors_meta)}</strong></div><div class="metric"><span class="muted">Measurements</span><strong>{sum(r['overall']['count'] for r in sensors_meta):,}</strong></div><div class="metric"><span class="muted">Labeled locations</span><strong>{len(locations)}</strong></div><div class="metric"><span class="muted">Closed visits</span><strong>{len(visits)}</strong></div><div class="metric"><span class="muted">Labeled time</span><strong>{sum(loc['total_duration_s'] for loc in locations):.1f}s</strong></div></div>'''
        f'''<p class="note">This release evaluates data availability and descriptive signal characteristics, not localization accuracy. Counts are recorded state changes, not a fixed sample rate. A first label at the start of an export may be a snapshot of an earlier state.</p>{warning}'''
        f'''<div id="session-tabs"><div class="tablist" role="tablist" aria-label="Experiment workspace">{tab_buttons}</div>{panels_html}</div>''',
        scripts='<script src="/static/palette.js" defer></script><script src="/static/tabs.js" defer></script><script src="/static/timeline.js" defer></script><script src="/static/analysis.js" defer></script>',
        active_nav='experiments',
    )


@app.post('/sessions/{sid}/delete')
def delete(sid: int, token: str = Form(...), confirm: str = Form('')):
    csrf(token)
    if confirm != 'yes':
        raise HTTPException(400, 'Deletion must be confirmed.')
    with closing(db()) as conn, conn:
        delete_experiment(conn, sid)
    recording_manager.clear_saved_outcome_for_session(sid)
    return RedirectResponse('/', status_code=303)
