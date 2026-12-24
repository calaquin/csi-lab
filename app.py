"""CSI Lab: local, consent-based offline review of Home Assistant experiments."""
import csv
import hashlib
import html
import io
import math
import os
import secrets
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 100_000
INACTIVE = {'not training', 'unknown', 'unavailable', ''}
CSS = '''
:root{color-scheme:light dark;--bg:#f7f8fa;--panel:#fff;--ink:#17202c;--muted:#647184;--line:#dce1e8;--accent:#087f83;--soft:#e8f5f3;--warn-bg:#fef3c7;--warn-ink:#92400e;--warn-line:#f59e0b} @media(prefers-color-scheme:dark){:root{--bg:#10151c;--panel:#19222d;--ink:#e7edf4;--muted:#a1aebe;--line:#344250;--accent:#61d4c5;--soft:#163631;--warn-bg:#2f2209;--warn-ink:#fcd34d;--warn-line:#b45309}}
*{box-sizing:border-box}body{background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,sans-serif;margin:0}main{max-width:1100px;margin:auto;padding:26px 18px 60px}header{display:flex;justify-content:space-between;gap:16px;align-items:center;border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:24px}a{color:var(--accent)}header a{text-decoration:none;font-size:22px;font-weight:800}h1{font-size:clamp(26px,5vw,38px);line-height:1.15;margin:0 0 12px}h2{font-size:19px;margin:0 0 14px}p{margin:8px 0 16px}.muted,small{color:var(--muted)}.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;margin:18px 0}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:20px 0}.metric{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}.metric strong{font-size:26px;display:block;line-height:1.3}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;vertical-align:top;padding:11px 10px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:600;white-space:nowrap}td.num{text-align:right;font-variant-numeric:tabular-nums}code{font-size:12px;overflow-wrap:anywhere}form label{display:block;margin:14px 0 6px;font-weight:600}input[type=text],input[type=file]{display:block;width:100%;max-width:600px;padding:10px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--ink)}button{border:0;border-radius:8px;padding:11px 16px;font-weight:650;font-size:14px;background:var(--accent);color:var(--bg);cursor:pointer;margin-top:12px}button:disabled{opacity:.45;cursor:not-allowed}.danger{background:transparent;color:#d65b52;border:1px solid #d65b52}.note{background:var(--soft);padding:12px 15px;border-radius:8px}.tag{color:var(--muted);font-size:12px;font-weight:600}.bar{height:5px;background:var(--line);border-radius:9px;min-width:70px;margin-top:6px}.bar i{height:5px;background:var(--accent);display:block;border-radius:9px}.check{font-weight:400!important}footer{font-size:12px;color:var(--muted);margin-top:30px}
.tl-controls{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin:12px 0}.tl-btn-group{display:flex;flex-wrap:wrap;gap:6px}.tl-btn{margin-top:0;padding:7px 12px;font-size:13px;background:var(--bg);color:var(--ink);border:1px solid var(--line)}.tl-btn:hover:not(:disabled){border-color:var(--accent)}.tl-range{font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}.tl-legend{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}.tl-toggle{display:inline-flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);cursor:pointer;font-size:13px;opacity:.62}.tl-toggle.active{opacity:1;border-color:var(--accent)}.tl-toggle input{margin:0;accent-color:var(--accent)}.tl-swatch{width:12px;height:12px;border-radius:3px;flex:0 0 auto}.tl-toggle-text{display:flex;flex-direction:column;line-height:1.2}.tl-toggle-text strong{font-size:12px}.tl-toggle-text code{font-size:11px;color:var(--muted)}.tl-keys{display:flex;flex-wrap:wrap;gap:10px;margin-left:auto;font-size:12px;color:var(--muted)}.tl-key{display:inline-flex;align-items:center;gap:5px}.tl-key-box{width:14px;height:10px;border-radius:2px;display:inline-block}.tl-key-active{background:rgba(8,127,131,.18);border:1px solid rgba(8,127,131,.65)}.tl-key-open{background:rgba(217,119,6,.18);border:1px dashed rgba(217,119,6,.75)}.tl-key-inactive{background:rgba(100,113,132,.12);border:1px solid var(--line)}.timeline-status{font-size:13px;margin:10px 0}.timeline-status.warn{background:var(--warn-bg);color:var(--warn-ink);border:1px solid var(--warn-line)}.tl-wrap{position:relative;width:100%;margin-top:10px;border-radius:10px;overflow:hidden;border:1px solid var(--line)}#timeline-canvas{display:block;width:100%;cursor:crosshair;touch-action:none}#timeline-canvas.dragging{cursor:grabbing}.tl-tooltip{position:absolute;z-index:5;pointer-events:none;background:var(--panel);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.45;box-shadow:0 6px 20px rgba(0,0,0,.18);max-width:340px;font-variant-numeric:tabular-nums}.tl-tip-head{font-weight:700;margin-bottom:2px}.tl-tip-label{color:var(--muted);margin-bottom:5px;border-bottom:1px solid var(--line);padding-bottom:4px}.tl-tip-row{display:flex;align-items:center;gap:6px}.tl-tip-dot{width:8px;height:8px;border-radius:50%;flex:0 0 auto}@media(max-width:640px){.panel{padding:14px}.tl-btn{padding:8px 11px}.tl-keys{margin-left:0}}
'''


def esc(x):
    return html.escape(str(x), quote=True)


def page(title, body, status=200, scripts=''):
    return HTMLResponse(f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} | CSI Lab</title><style>{CSS}</style></head><body><main><header><a href="/">CSI Lab</a><span class="tag">v0.1.0 · Offline research</span></header>{body}<footer>Local experiment review · No live tracking · Import only your own or explicitly consented data.</footer></main>{scripts}</body></html>''', status_code=status)


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('A timezone is required in every timestamp.')
    return parsed.timestamp()


def fmt_time(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def parse_csv(blob):
    """Accept exactly three movement score streams and one manual label stream."""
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
        sensor = entity.startswith('sensor.') and entity.endswith('_movement_score')
        label = entity.startswith('input_select.') and entity.endswith('csi_training_location')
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
                if len(state) > 100:
                    raise ValueError('Invalid label')
                labels[entity].append((t, state))
        except (ValueError, OverflowError):
            invalid += 1
    if len(samples) != 3 or len(labels) != 1:
        raise ValueError('Select exactly three Movement Score entities and one CSI Training Location helper in Home Assistant History.')
    label_entity, changes = next(iter(labels.items()))
    changes.sort(key=lambda p: p[0])
    for values in samples.values():
        values.sort(key=lambda p: p[0])
    # Do not infer an end time for a final active label. Only explicit closed intervals count.
    intervals = [(a[0], b[0], a[1]) for a, b in zip(changes, changes[1:])
                 if a[1].casefold() not in INACTIVE and b[0] > a[0]]
    return samples, label_entity, changes, intervals, invalid, ignored


SCHEMA = '''
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, imported TEXT NOT NULL, label_entity TEXT NOT NULL, invalid INTEGER NOT NULL, ignored INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS samples(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, entity TEXT NOT NULL, ts REAL NOT NULL, score REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sample_lookup ON samples(session_id, entity, ts);
CREATE TABLE IF NOT EXISTS labels(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, ts REAL NOT NULL, room TEXT NOT NULL);
'''


def db():
    path = Path(os.getenv('CSI_DB', '/data/csi-lab.sqlite3'))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.executescript(SCHEMA)
    return conn


app = FastAPI(title='CSI Lab', docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=Path(__file__).resolve().parent / 'static'), name='static')
CSRF = secrets.token_urlsafe(32)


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
        rows = conn.execute('SELECT s.*, (SELECT COUNT(*) FROM samples WHERE session_id=s.id) AS n, (SELECT COUNT(*) FROM labels WHERE session_id=s.id) AS l FROM sessions s ORDER BY id DESC').fetchall()
    listing = ''.join(f'<tr><td><a href="/sessions/{r["id"]}">{esc(r["name"])}</a></td><td>{esc(r["imported"])}</td><td>{r["n"]:,}</td><td>{r["l"]:,}</td></tr>' for r in rows)
    if not listing:
        listing = '<tr><td colspan="4" class="muted">No experiments imported yet.</td></tr>'
    return page('Experiments', f'''<h1>Wireless sensing experiments</h1><p class="muted">Review manually labeled Home Assistant recordings, check data quality, and prepare independent experiments for evaluation.</p><div class="metrics"><div class="metric"><span class="muted">Experiments</span><strong>{len(rows)}</strong></div><div class="metric"><span class="muted">Measurements</span><strong>{sum(r['n'] for r in rows):,}</strong></div><div class="metric"><span class="muted">Label records</span><strong>{sum(r['l'] for r in rows):,}</strong></div></div><section class="panel"><h2>Import an experiment</h2><form action="/import" method="post" enctype="multipart/form-data"><input type="hidden" name="token" value="{CSRF}"><label for="name">Experiment name</label><input id="name" name="name" type="text" maxlength="100" required placeholder="Experiment 001"><label for="file">Home Assistant history CSV</label><input id="file" name="file" type="file" accept=".csv,text/csv" required><label class="check"><input type="checkbox" name="consent" value="yes" required> This recording contains only my own or explicitly consented experimental data.</label><button type="submit">Import experiment</button></form><p class="muted"><small>Use a separate export for each independent recording. Up to 5 MiB. No cloud processing.</small></p></section><section class="panel"><h2>Experiment library</h2><div class="scroll"><table><thead><tr><th>Experiment</th><th>Imported</th><th>Measurements</th><th>Labels</th></tr></thead><tbody>{listing}</tbody></table></div></section>''')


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
        cur = conn.execute('INSERT INTO sessions(name,digest,imported,label_entity,invalid,ignored) VALUES(?,?,?,?,?,?)', (name.strip(),digest,datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),label_entity,invalid,ignored))
        sid = cur.lastrowid
        conn.executemany('INSERT INTO samples VALUES(?,?,?,?)', ((sid,e,t,v) for e,vs in samples.items() for t,v in vs))
        conn.executemany('INSERT INTO labels VALUES(?,?,?)', ((sid,t,r) for t,r in labels))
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


@app.get('/sessions/{sid}/timeline')
def session_timeline(sid: int, start: float | None = None, end: float | None = None, max_points: int = 4000):
    if start is not None and not math.isfinite(start):
        raise HTTPException(400, 'Invalid start timestamp.')
    if end is not None and not math.isfinite(end):
        raise HTTPException(400, 'Invalid end timestamp.')
    if start is not None and end is not None and start > end:
        raise HTTPException(400, 'start must not exceed end.')
    max_points = max(100, min(20000, max_points))
    with closing(db()) as conn:
        s = conn.execute('SELECT id, name, label_entity FROM sessions WHERE id=?', (sid,)).fetchone()
        if not s:
            raise HTTPException(404, 'Experiment not found')
        labels = conn.execute('SELECT ts, room FROM labels WHERE session_id=? ORDER BY ts, rowid', (sid,)).fetchall()
        sensors = conn.execute('SELECT entity, COUNT(*) AS n, MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM samples WHERE session_id=? GROUP BY entity ORDER BY entity', (sid,)).fetchall()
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
            points, is_ds = downsample_min_max(rows, max_points)
            series.append({
                'node': idx,
                'entity': sensor['entity'],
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
        'domain_start': domain_start,
        'domain_end': domain_end,
        'window_start': start if start is not None else domain_start,
        'window_end': end if end is not None else domain_end,
        'downsampled': downsampled,
        'downsampling_method': 'min_max_envelope' if downsampled else None,
        'total_samples': sum(item['total_samples'] for item in series),
        'displayed_samples': sum(item['displayed_samples'] for item in series),
        'max_points_per_sensor': max_points,
        'series': series,
        'closed_intervals': intervals,
        'open_label': open_label,
        'segments': segments,
        'label_events': label_events,
    }


@app.get('/sessions/{sid}', response_class=HTMLResponse)
def session(sid: int):
    with closing(db()) as conn:
        s = conn.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
        if not s:
            raise HTTPException(404, 'Experiment not found')
        labels = conn.execute('SELECT ts, room FROM labels WHERE session_id=? ORDER BY ts,rowid', (sid,)).fetchall()
        sensors = conn.execute('SELECT entity, COUNT(*) n, MIN(ts) start, MAX(ts) end FROM samples WHERE session_id=? GROUP BY entity ORDER BY entity', (sid,)).fetchall()
        intervals = closed_intervals(labels)
        rooms = defaultdict(lambda: [0, 0.0, [0]*len(sensors)])
        visits = []
        for start,end,room in intervals:
            row = rooms[room]
            row[0] += 1; row[1] += end-start
            counts=[]
            for i, sensor in enumerate(sensors):
                n = conn.execute('SELECT COUNT(*) FROM samples WHERE session_id=? AND entity=? AND ts>=? AND ts<?',(sid,sensor['entity'],start,end)).fetchone()[0]
                counts.append(n); row[2][i] += n
            visits.append(f'<tr><td>{esc(room)}</td><td>{esc(fmt_time(start))}</td><td class="num">{end-start:.1f}s</td>'+''.join(f'<td class="num">{n:,}</td>' for n in counts)+'</tr>')
        nodes = ''.join(f'<tr><td>Node {i+1}<br><code>{esc(r["entity"])}</code></td><td class="num">{r["n"]:,}</td><td>{esc(fmt_time(r["start"]))}</td><td>{esc(fmt_time(r["end"]))}</td></tr>' for i,r in enumerate(sensors))
    room_rows = ''.join(f'<tr><td>{esc(room)}</td><td class="num">{r[0]}</td><td class="num">{r[1]:.1f}s</td>'+''.join(f'<td class="num">{n:,}</td>' for n in r[2])+'</tr>' for room,r in sorted(rooms.items()))
    headings = ''.join(f'<th>Node {i+1}</th>' for i in range(len(sensors)))
    open_label = bool(labels and labels[-1]['room'].casefold() not in INACTIVE)
    warning = '<p class="note">The final active label has no explicit end and is excluded from duration summaries.</p>' if open_label else ''
    timeline_section = f'''<section class="panel" id="timeline-panel" data-session-id="{sid}"><h2>Signal timeline</h2><p class="muted">Processed Home Assistant movement scores (0–1, not raw CSI). Scroll or pinch to zoom, drag to pan, and hover or tap to inspect recorded state-change timestamps. Labels reflect manual experimental annotations rather than independently verified ground truth.</p><div class="tl-controls"><div class="tl-btn-group"><button type="button" class="tl-btn" id="tl-zoom-in" title="Zoom in (+)">Zoom in +</button><button type="button" class="tl-btn" id="tl-zoom-out" title="Zoom out (-)">Zoom out −</button><button type="button" class="tl-btn" id="tl-pan-left" title="Pan left (Left Arrow)">← Pan</button><button type="button" class="tl-btn" id="tl-pan-right" title="Pan right (Right Arrow)">Pan →</button><button type="button" class="tl-btn" id="tl-reset" title="Reset zoom (0)">Reset zoom</button></div><span class="tl-range" id="timeline-range"></span></div><div class="tl-legend" id="timeline-legend"></div><p class="note timeline-status" id="timeline-status">Loading timeline data…</p><div class="tl-wrap" id="timeline-wrap"><canvas id="timeline-canvas" tabindex="0" aria-label="Interactive movement score timeline"></canvas><div class="tl-tooltip" id="timeline-tooltip" hidden></div></div><p class="muted"><small>Gaps show intervals with no recorded state changes (steady state or unrecorded interval), not proven sensor failure. Missing measurements are not interpolated.</small></p></section>'''
    return page(s['name'], f'''<a href="/">← Experiments</a><h1>{esc(s['name'])}</h1><p class="muted">Imported {esc(s['imported'])} · Labels: <code>{esc(s['label_entity'])}</code></p><div class="metrics"><div class="metric"><span class="muted">Measurements</span><strong>{sum(r['n'] for r in sensors):,}</strong></div><div class="metric"><span class="muted">Labeled locations</span><strong>{len(rooms)}</strong></div><div class="metric"><span class="muted">Closed visits</span><strong>{len(intervals)}</strong></div><div class="metric"><span class="muted">Labeled time</span><strong>{sum(e-a for a,e,_ in intervals):.1f}s</strong></div></div><p class="note">This release measures data availability, not localization accuracy. Counts are recorded state changes, not a fixed sample rate. A first label at the start of an export may be a snapshot of an earlier state.</p>{warning}{timeline_section}<section class="panel"><h2>Sensor coverage</h2><p class="muted">Invalid selected records: {s['invalid']:,} · Ignored unrelated records: {s['ignored']:,}</p><div class="scroll"><table><thead><tr><th>Sensor</th><th>Records</th><th>First reading</th><th>Last reading</th></tr></thead><tbody>{nodes}</tbody></table></div></section><section class="panel"><h2>Location coverage</h2><p class="muted">Only closed manual label intervals are included. Node columns show recorded measurements within those intervals.</p><div class="scroll"><table><thead><tr><th>Location</th><th>Visits</th><th>Duration</th>{headings}</tr></thead><tbody>{room_rows or '<tr><td colspan="6">No closed labeled visits.</td></tr>'}</tbody></table></div></section><section class="panel"><h2>Individual visits</h2><div class="scroll"><table><thead><tr><th>Location</th><th>Start</th><th>Duration</th>{headings}</tr></thead><tbody>{''.join(visits) or '<tr><td colspan="6">No closed labeled visits.</td></tr>'}</tbody></table></div></section><section class="panel"><h2>Delete experiment</h2><p>Remove this experiment and its stored measurements and labels from the active database. This is not guaranteed secure erasure from the filesystem or backups.</p><form action="/sessions/{sid}/delete" method="post"><input type="hidden" name="token" value="{CSRF}"><label class="check"><input type="checkbox" name="confirm" value="yes" required> Confirm deletion</label><button class="danger">Delete experiment</button></form></section>''', scripts='<script src="/static/timeline.js" defer></script>')


@app.post('/sessions/{sid}/delete')
def delete(sid: int, token: str = Form(...), confirm: str = Form('')):
    csrf(token)
    if confirm != 'yes':
        raise HTTPException(400, 'Deletion must be confirmed.')
    with closing(db()) as conn, conn:
        conn.execute('DELETE FROM sessions WHERE id=?', (sid,))
    return RedirectResponse('/', status_code=303)
