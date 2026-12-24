from fastapi.testclient import TestClient
from app import app, parse_csv, CSRF
import pytest

CSV = b'''entity_id,state,last_changed
sensor.node_a_movement_score,0.2,2026-12-23T12:00:01Z
sensor.node_b_movement_score,0.3,2026-12-23T12:00:02Z
sensor.node_c_movement_score,0.4,2026-12-23T12:00:03Z
input_select.csi_training_location,Test room,2026-12-23T12:00:00Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:04Z
'''


def test_parse():
    samples, entity, labels, intervals, invalid, ignored = parse_csv(CSV)
    assert len(samples) == 3 and len(labels) == 2
    assert intervals[0][1] - intervals[0][0] == 4
    assert invalid == ignored == 0


def test_bad_csv():
    with pytest.raises(ValueError):
        parse_csv(b'wrong,column\n1,2\n')


def test_open_interval():
    assert not parse_csv(CSV.rsplit(b'input_select', 1)[0])[3]


def test_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)
    assert client.get('/health').json() == {'status':'ok'}
    data = {'name':'<script>test</script>', 'consent':'yes', 'token':CSRF}
    files = {'file':('history.csv',CSV,'text/csv')}
    response = client.post('/import',data=data,files=files,follow_redirects=False)
    assert response.status_code == 303
    url = response.headers['location']
    assert client.get(url).status_code == 200
    assert '&lt;script&gt;test&lt;/script&gt;' in client.get(url).text
    assert 'Test room' in client.get(url).text
    assert client.post('/import',data=data,files=files,follow_redirects=False).headers['location'] == url
    assert client.post(url+'/delete',data={'token':'wrong','confirm':'yes'}).status_code == 403
    assert client.post(url+'/delete',data={'token':CSRF,'confirm':'yes'},follow_redirects=False).status_code == 303
    assert client.get(url).status_code == 404


def test_consent_required(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client=TestClient(app)
    assert client.post('/import', data={'name':'Test','token':CSRF},files={'file':('history.csv',CSV,'text/csv')}).status_code == 400


def test_timeline_closed_and_unfinished_labels(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)
    csv_data = b'''entity_id,state,last_changed
input_select.csi_training_location,Room <script>A</script>,2026-12-23T12:00:00Z
sensor.node_a_movement_score,0.15,2026-12-23T12:00:01Z
sensor.node_b_movement_score,0.25,2026-12-23T12:00:02Z
sensor.node_c_movement_score,0.35,2026-12-23T12:00:03Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:05Z
sensor.node_a_movement_score,0.05,2026-12-23T12:00:07Z
input_select.csi_training_location,Room B,2026-12-23T12:00:10Z
sensor.node_c_movement_score,0.85,2026-12-23T12:00:15Z
'''
    resp = client.post(
        '/import',
        data={'name': '<b>Exp 1</b>', 'consent': 'yes', 'token': CSRF},
        files={'file': ('synthetic.csv', csv_data, 'text/csv')},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    session_url = resp.headers['location']

    page_resp = client.get(session_url)
    assert page_resp.status_code == 200
    assert 'id="timeline-panel"' in page_resp.text
    assert '/static/timeline.js' in page_resp.text
    assert '&lt;b&gt;Exp 1&lt;/b&gt;' in page_resp.text
    assert '&lt;script&gt;A&lt;/script&gt;' in page_resp.text
    assert '<script>A</script>' not in page_resp.text
    csp = page_resp.headers['content-security-policy']
    assert "script-src 'self'" in csp
    assert "connect-src 'self'" in csp
    assert 'unsafe-eval' not in csp

    static_resp = client.get('/static/timeline.js')
    assert static_resp.status_code == 200

    tl_resp = client.get(f'{session_url}/timeline')
    assert tl_resp.status_code == 200
    tl = tl_resp.json()

    assert tl['name'] == '<b>Exp 1</b>'
    assert tl['downsampled'] is False
    assert tl['total_samples'] == 5
    assert len(tl['series']) == 3

    by_entity = {item['entity']: item for item in tl['series']}
    assert by_entity['sensor.node_a_movement_score']['node'] == 1
    assert by_entity['sensor.node_b_movement_score']['node'] == 2
    assert by_entity['sensor.node_c_movement_score']['node'] == 3

    t0 = 1798027200.0  # 2026-12-23T12:00:00Z
    assert by_entity['sensor.node_a_movement_score']['points'] == [[t0 + 1, 0.15], [t0 + 7, 0.05]]
    assert by_entity['sensor.node_b_movement_score']['points'] == [[t0 + 2, 0.25]]
    assert by_entity['sensor.node_c_movement_score']['points'] == [[t0 + 3, 0.35], [t0 + 15, 0.85]]

    # Closed active interval excludes inactive and unfinished intervals
    assert tl['closed_intervals'] == [{'start': t0, 'end': t0 + 5, 'label': 'Room <script>A</script>'}]
    # Unfinished trailing active label must never infer an end time
    assert tl['open_label'] == {'start': t0 + 10, 'end': None, 'label': 'Room B'}
    assert len(tl['segments']) == 3
    assert tl['segments'][1] == {'start': t0 + 5, 'end': t0 + 10, 'label': 'Not Training', 'active': False, 'closed': True}
    assert tl['segments'][2] == {'start': t0 + 10, 'end': None, 'label': 'Room B', 'active': True, 'closed': False}


def test_timeline_unknown_and_invalid_queries(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)
    assert client.get('/sessions/9999/timeline').status_code == 404

    resp = client.post(
        '/import',
        data={'name': 'Valid', 'consent': 'yes', 'token': CSRF},
        files={'file': ('history.csv', CSV, 'text/csv')},
        follow_redirects=False,
    )
    session_url = resp.headers['location']
    assert client.get(f'{session_url}/timeline?start=20&end=10').status_code == 400
    assert client.get(f'{session_url}/timeline?start=nan').status_code == 400

    # Deletion still removes session and timeline returns 404
    assert client.post(f'{session_url}/delete', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303
    assert client.get(f'{session_url}/timeline').status_code == 404


def test_timeline_downsampling_and_zoom_window(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    lines = ['entity_id,state,last_changed']
    for i in range(450):
        # 2026-12-23T12:00:00Z + i seconds
        hh = 12 + (i // 3600)
        mm = (i % 3600) // 60
        ss = i % 60
        ts = f'2026-12-23T{hh:02d}:{mm:02d}:{ss:02d}Z'
        score = ((i * 37) % 101) / 100.0
        lines.append(f'sensor.node_a_movement_score,{score:.2f},{ts}')
    lines.append('sensor.node_b_movement_score,0.20,2026-12-23T12:00:10Z')
    lines.append('sensor.node_c_movement_score,0.80,2026-12-23T12:00:20Z')
    lines.append('input_select.csi_training_location,Hallway,2026-12-23T12:00:00Z')
    lines.append('input_select.csi_training_location,Not Training,2026-12-23T12:05:00Z')
    big_csv = '\n'.join(lines).encode('utf-8')

    resp = client.post(
        '/import',
        data={'name': 'Large synthetic', 'consent': 'yes', 'token': CSRF},
        files={'file': ('large.csv', big_csv, 'text/csv')},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    session_url = resp.headers['location']

    ds_resp = client.get(f'{session_url}/timeline?max_points=100')
    assert ds_resp.status_code == 200
    ds = ds_resp.json()
    assert ds['downsampled'] is True
    assert ds['downsampling_method'] == 'min_max_envelope'
    node_a = ds['series'][0]
    assert node_a['total_samples'] == 450
    assert node_a['displayed_samples'] <= 100
    assert node_a['downsampled'] is True

    # Verify every downsampled point is an exact stored measurement (no synthetic averages)
    full_resp = client.get(f'{session_url}/timeline?max_points=1000')
    assert full_resp.status_code == 200
    full_pts = full_resp.json()['series'][0]['points']
    full_set = {(p[0], p[1]) for p in full_pts}
    assert all((p[0], p[1]) in full_set for p in node_a['points'])

    # Zooming into a narrow window returns full resolution for that window
    t0 = full_pts[0][0]
    zoom_resp = client.get(f'{session_url}/timeline?start={t0 + 10}&end={t0 + 40}&max_points=100')
    assert zoom_resp.status_code == 200
    zoomed = zoom_resp.json()
    assert zoomed['downsampled'] is False
    assert zoomed['series'][0]['window_samples'] == 31
    assert zoomed['series'][0]['displayed_samples'] == 31


def test_timeline_near_row_limit_responsiveness(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    # 90,000 sample rows (30,000 per sensor) + 2 label rows, staying under 5 MiB and 100,000 rows
    lines = ['entity_id,state,last_changed']
    for i in range(30000):
        hh = 12 + (i // 3600)
        mm = (i % 3600) // 60
        ss = i % 60
        ts = f'2026-12-23T{hh:02d}:{mm:02d}:{ss:02d}Z'
        v = (i % 100) / 100.0
        lines.append(f'sensor.a_movement_score,{v:.2f},{ts}')
        lines.append(f'sensor.b_movement_score,{v:.2f},{ts}')
        lines.append(f'sensor.c_movement_score,{v:.2f},{ts}')
    lines.append('input_select.csi_training_location,Lab,2026-12-23T12:00:00Z')
    lines.append('input_select.csi_training_location,Not Training,2026-12-23T14:00:00Z')
    payload = '\n'.join(lines).encode('utf-8')
    assert len(payload) < 5 * 1024 * 1024

    resp = client.post(
        '/import',
        data={'name': '90k synthetic', 'consent': 'yes', 'token': CSRF},
        files={'file': ('90k.csv', payload, 'text/csv')},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    session_url = resp.headers['location']

    tl = client.get(f'{session_url}/timeline').json()
    assert tl['total_samples'] == 90000
    assert tl['downsampled'] is True
    assert tl['displayed_samples'] <= 12000
    assert all(len(s['points']) <= 4000 for s in tl['series'])


