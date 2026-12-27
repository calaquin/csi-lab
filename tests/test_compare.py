import time
import tracemalloc
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from analysis import compare_experiments
from app import CSRF, app


def _import_csv(client, name, csv_bytes):
    resp = client.post(
        '/import',
        data={'name': name, 'consent': 'yes', 'token': CSRF},
        files={'file': (f'{name}.csv', csv_bytes, 'text/csv')},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return resp.headers['location']


def test_navigation_about_and_tabbed_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    home = client.get('/')
    assert home.status_code == 200
    assert 'href="/" aria-current="page">Experiments</a>' in home.text
    assert 'href="/compare">Compare</a>' in home.text
    assert 'href="/about">About</a>' in home.text

    about = client.get('/about')
    assert about.status_code == 200
    assert 'href="/about" aria-current="page">About</a>' in about.text
    assert 'MIT License' in about.text
    assert 'Hyndman-Fan Type 7' in about.text
    assert 'sensor_aliases' in about.text

    csv_data = b'''entity_id,state,last_changed
input_select.csi_training_location,Office,2026-12-23T12:00:00Z
sensor.a_movement_score,0.2,2026-12-23T12:00:01Z
sensor.b_movement_score,0.4,2026-12-23T12:00:02Z
sensor.c_movement_score,0.6,2026-12-23T12:00:03Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:15Z
'''
    url = _import_csv(client, 'Tabbed Exp', csv_data)

    # Default overview tab active
    default_page = client.get(url)
    assert default_page.status_code == 200
    for tab in ('overview', 'timeline', 'analysis', 'visits', 'diagnostics', 'settings'):
        assert f'id="tab-{tab}"' in default_page.text
        assert f'id="panel-{tab}"' in default_page.text
    assert 'id="tab-overview" data-tab="overview" aria-controls="panel-overview" aria-selected="true"' in default_page.text
    assert 'id="panel-diagnostics" data-tab-panel="diagnostics" aria-labelledby="tab-diagnostics" hidden' in default_page.text
    assert '/static/tabs.js' in default_page.text

    # Direct ?tab=diagnostics selects Diagnostics server-side and keeps summary metrics above tabs
    diag_page = client.get(f'{url}?tab=diagnostics')
    assert diag_page.status_code == 200
    assert '<h1>Tabbed Exp</h1>' in diag_page.text
    assert 'id="tab-diagnostics" data-tab="diagnostics" aria-controls="panel-diagnostics" aria-selected="true"' in diag_page.text
    assert 'id="panel-diagnostics" data-tab-panel="diagnostics" aria-labelledby="tab-diagnostics">' in diag_page.text
    assert 'id="panel-overview" data-tab-panel="overview" aria-labelledby="tab-overview" hidden' in diag_page.text
    assert client.get('/static/tabs.js').status_code == 200
    assert client.get('/static/compare.js').status_code == 200


def test_compare_selection_bounds_and_missing_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    assert client.get('/compare').status_code == 200
    assert client.get('/compare/data').status_code == 400
    assert client.get('/compare/data?ids=1').status_code == 400
    assert client.get('/compare/data?ids=1&ids=1').status_code == 400
    assert client.get('/compare/data?ids=abc&ids=2').status_code == 400
    assert client.get('/compare/data?ids=1&ids=2&ids=3&ids=4&ids=5&ids=6').status_code == 400
    assert client.get('/compare/data?ids=1&ids=999').status_code == 404

    # Graceful HTML error banner on /compare for nonexistent or out-of-range selections
    bad_html = client.get('/compare?ids=1&ids=999')
    assert bad_html.status_code == 200
    assert 'Selection error' in bad_html.text

    too_many_html = client.get('/compare?ids=1&ids=2&ids=3&ids=4&ids=5&ids=6')
    assert too_many_html.status_code == 200
    assert 'Select between 2 and 5' in too_many_html.text


def test_compare_matching_sensors_unequal_counts_and_escaping(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    # Exp 1: 20 samples of 0.10 in Studio for sensor.x, 1 sample in Kitchen
    lines1 = ['entity_id,state,last_changed', 'input_select.csi_training_location,Studio,2026-12-23T10:00:00Z']
    for i in range(1, 21):
        lines1.append(f'sensor.x_movement_score,0.10,2026-12-23T10:00:{i:02d}Z')
    lines1.extend([
        'sensor.y_movement_score,0.20,2026-12-23T10:00:05Z',
        'sensor.z_movement_score,0.30,2026-12-23T10:00:06Z',
        'input_select.csi_training_location,Kitchen <script>1</script>,2026-12-23T10:01:00Z',
        'sensor.x_movement_score,0.50,2026-12-23T10:01:05Z',
        'input_select.csi_training_location,Not Training,2026-12-23T10:01:20Z',
    ])

    # Exp 2 (disjoint day, sensors listed in reverse order in CSV, only 2 samples of 0.90 in Studio)
    csv2 = b'''entity_id,state,last_changed
input_select.csi_training_location,Studio,2026-12-24T10:00:00Z
sensor.z_movement_score,0.70,2026-12-24T10:00:01Z
sensor.y_movement_score,0.40,2026-12-24T10:00:02Z
sensor.x_movement_score,0.90,2026-12-24T10:00:03Z
sensor.x_movement_score,0.90,2026-12-24T10:00:04Z
input_select.csi_training_location,Not Training,2026-12-24T10:00:10Z
'''

    u1 = _import_csv(client, '<script>Run 1</script>', '\n'.join(lines1).encode('utf-8'))
    u2 = _import_csv(client, 'Run 2', csv2)
    id1 = int(u1.rsplit('/', 1)[-1])
    id2 = int(u2.rsplit('/', 1)[-1])

    # Set alias with HTML chars
    client.post(f'{u1}/aliases', data={'token': CSRF, 'entity_1': 'sensor.x_movement_score', 'alias_1': '<b>Sensor X</b>'})

    cmp_html = client.get(f'/compare?ids={id1}&ids={id2}')
    assert cmp_html.status_code == 200
    assert '&lt;script&gt;Run 1&lt;/script&gt;' in cmp_html.text
    assert '<script>Run 1</script>' not in cmp_html.text
    assert '&lt;b&gt;Sensor X&lt;/b&gt;' in cmp_html.text
    assert '<b>Sensor X</b>' not in cmp_html.text
    assert 'Kitchen &lt;script&gt;1&lt;/script&gt;' in cmp_html.text
    assert '/static/compare.js' in cmp_html.text

    data = client.get(f'/compare/data?ids={id1},{id2}').json()
    assert data['matching_sensors'] is True
    assert [c['entity'] for c in data['canonical_sensors']] == [
        'sensor.x_movement_score',
        'sensor.y_movement_score',
        'sensor.z_movement_score',
    ]

    locs = {l['label']: l for l in data['locations']}
    assert set(locs) == {'Studio', 'Kitchen <script>1</script>'}
    studio = locs['Studio']
    assert studio['recordings_present'] == 2
    assert studio['is_single_recording'] is False

    # Equal recording weight: (0.10 + 0.90) / 2 = 0.50, NOT sample-count weighted (20*0.10 + 2*0.90)/22
    sx_acr = studio['across_recording']['sensor.x_movement_score']
    assert sx_acr['contributing_recordings'] == 2
    assert sx_acr['mean_of_means'] == pytest.approx(0.50)
    assert sx_acr['mean_min'] == pytest.approx(0.10)
    assert sx_acr['mean_max'] == pytest.approx(0.90)

    kitchen = locs['Kitchen <script>1</script>']
    assert kitchen['recordings_present'] == 1
    assert kitchen['is_single_recording'] is True
    assert kitchen['per_recording'][1]['present'] is False
    # Missing sensor y and z in Kitchen for Run 1 flagged
    miss = data['repeatability_diagnostics']['missing_sensor_observations']
    assert any(m['location'] == 'Kitchen <script>1</script>' and m['entity'] == 'sensor.y_movement_score' for m in miss)


def test_compare_differing_sensors_and_overlaps_and_empty_labels(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    # Exp 1: sensors a, b, c with open label only (empty closed locations)
    csv1 = b'''entity_id,state,last_changed
input_select.csi_training_location,Hallway,2026-12-23T12:00:00Z
sensor.a_movement_score,0.2,2026-12-23T12:00:01Z
sensor.b_movement_score,0.3,2026-12-23T12:00:02Z
sensor.c_movement_score,0.4,2026-12-23T12:00:03Z
'''
    # Exp 2: DIFFERENT sensors d, e, f overlapping in time
    csv2 = b'''entity_id,state,last_changed
input_select.csi_training_location,Hallway,2026-12-23T12:00:01Z
sensor.d_movement_score,0.5,2026-12-23T12:00:02Z
sensor.e_movement_score,0.6,2026-12-23T12:00:03Z
sensor.f_movement_score,0.7,2026-12-23T12:00:04Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:10Z
'''
    # Exp 3: sensors a, b, c overlapping Exp 1 in time
    csv3 = b'''entity_id,state,last_changed
input_select.csi_training_location,Hallway,2026-12-23T12:00:02Z
sensor.a_movement_score,0.8,2026-12-23T12:00:03Z
sensor.b_movement_score,0.9,2026-12-23T12:00:04Z
sensor.c_movement_score,0.1,2026-12-23T12:00:05Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:12Z
'''
    id1 = int(_import_csv(client, 'E1', csv1).rsplit('/', 1)[-1])
    id2 = int(_import_csv(client, 'E2', csv2).rsplit('/', 1)[-1])
    id3 = int(_import_csv(client, 'E3', csv3).rsplit('/', 1)[-1])

    diff = client.get(f'/compare/data?ids={id1}&ids={id2}').json()
    assert diff['matching_sensors'] is False
    assert diff['unavailable_reason'] is not None
    assert diff['canonical_sensors'] == []
    assert len(diff['repeatability_diagnostics']['distinct_configurations']) == 2
    assert len(diff['repeatability_diagnostics']['overlapping_pairs']) == 1
    assert diff['repeatability_diagnostics']['overlapping_pairs'][0]['matching_sensors'] is False

    diff_html = client.get(f'/compare?ids={id1}&ids={id2}')
    assert diff_html.status_code == 200
    assert 'Different sensors' in diff_html.text

    # Matching sensors (E1 and E3) with overlap + E1 having 0 closed locations
    ov = client.get(f'/compare/data?ids={id1}&ids={id3}').json()
    assert ov['matching_sensors'] is True
    assert len(ov['repeatability_diagnostics']['overlapping_pairs']) == 1
    assert ov['repeatability_diagnostics']['overlapping_pairs'][0]['matching_sensors'] is True
    assert ov['locations'][0]['across_recording']['sensor.a_movement_score']['contributing_recordings'] == 1
    assert ov['locations'][0]['across_recording']['sensor.a_movement_score']['mean_sd'] is None

    # Deletion of one session causes /compare/data to 404 and /compare to show graceful error
    assert client.post(f'/sessions/{id3}/delete', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303
    assert client.get(f'/compare/data?ids={id1}&ids={id3}').status_code == 404
    assert 'Selection error' in client.get(f'/compare?ids={id1}&ids={id3}').text


def test_compare_large_recordings_bounded_performance(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    def make_big_csv(day, offset):
        lines = ['entity_id,state,last_changed', f'input_select.csi_training_location,Lab,2026-12-{day:02d}T12:00:00Z']
        for i in range(20000):
            hh = 12 + (i // 3600)
            mm = (i % 3600) // 60
            ss = i % 60
            ts = f'2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}Z'
            v = ((i + offset) % 100) / 100.0
            lines.append(f'sensor.a_movement_score,{v:.2f},{ts}')
            lines.append(f'sensor.b_movement_score,{v:.2f},{ts}')
            lines.append(f'sensor.c_movement_score,{v:.2f},{ts}')
        lines.append(f'input_select.csi_training_location,Not Training,2026-12-{day:02d}T18:00:00Z')
        return '\n'.join(lines).encode('utf-8')

    id1 = int(_import_csv(client, 'Big 1', make_big_csv(20, 0)).rsplit('/', 1)[-1])
    id2 = int(_import_csv(client, 'Big 2', make_big_csv(21, 5)).rsplit('/', 1)[-1])

    t0 = time.perf_counter()
    res = client.get(f'/compare/data?ids={id1}&ids={id2}')
    elapsed = time.perf_counter() - t0
    assert res.status_code == 200
    payload = res.json()
    assert payload['summaries'][0]['total_samples'] == 60000
    assert payload['summaries'][1]['total_samples'] == 60000
    # Payload contains compact summaries, never raw 60k point lists
    assert len(res.content) < 50_000
    assert elapsed < 5.0


@pytest.mark.parametrize('sensor_count', [1, 6, 16])
def test_compare_compatible_variable_sensor_counts(tmp_path, monkeypatch, sensor_count):
    monkeypatch.setenv('CSI_DB', str(tmp_path / f'cmp_{sensor_count}.db'))
    client = TestClient(app)

    def make_csv(day, base):
        lines = ['entity_id,state,last_changed', f'input_select.csi_training_location,Office,2026-12-{day:02d}T10:00:00Z']
        for i in range(1, sensor_count + 1):
            v = min(0.95, base + i * 0.02)
            lines.append(f'sensor.n{i:02d}_movement_score,{v:.2f},2026-12-{day:02d}T10:00:{i:02d}Z')
        lines.append(f'input_select.csi_training_location,Not Training,2026-12-{day:02d}T10:01:00Z')
        return '\n'.join(lines).encode('utf-8')

    id1 = int(_import_csv(client, 'Run A', make_csv(10, 0.10)).rsplit('/', 1)[-1])
    id2 = int(_import_csv(client, 'Run B', make_csv(11, 0.50)).rsplit('/', 1)[-1])

    data = client.get(f'/compare/data?ids={id1}&ids={id2}').json()
    assert data['matching_sensors'] is True
    assert len(data['canonical_sensors']) == sensor_count
    assert [s['sensor_count'] for s in data['summaries']] == [sensor_count, sensor_count]

    html_resp = client.get(f'/compare?ids={id1}&ids={id2}')
    assert html_resp.status_code == 200
    assert f'same {sensor_count} canonical sensor' in html_resp.text


def test_compare_incompatible_different_sensor_counts_even_with_matching_aliases(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'cmp_incompat.db'))
    client = TestClient(app)

    csv_2 = b'''entity_id,state,last_changed
input_select.csi_training_location,Office,2026-12-12T10:00:00Z
sensor.a_movement_score,0.20,2026-12-12T10:00:01Z
sensor.b_movement_score,0.40,2026-12-12T10:00:02Z
input_select.csi_training_location,Not Training,2026-12-12T10:00:30Z
'''
    csv_3 = b'''entity_id,state,last_changed
input_select.csi_training_location,Office,2026-12-13T10:00:00Z
sensor.a_movement_score,0.30,2026-12-13T10:00:01Z
sensor.b_movement_score,0.50,2026-12-13T10:00:02Z
sensor.c_movement_score,0.70,2026-12-13T10:00:03Z
input_select.csi_training_location,Not Training,2026-12-13T10:00:30Z
'''
    u2 = _import_csv(client, 'Two Sensors', csv_2)
    u3 = _import_csv(client, 'Three Sensors', csv_3)
    id2 = int(u2.rsplit('/', 1)[-1])
    id3 = int(u3.rsplit('/', 1)[-1])

    # Even if sensors share identical aliases across recordings, 2 vs 3 configurations must remain incompatible
    client.post(f'{u2}/aliases', data={'token': CSRF, 'entity_1': 'sensor.a_movement_score', 'alias_1': 'Desk'})
    client.post(f'{u3}/aliases', data={'token': CSRF, 'entity_3': 'sensor.c_movement_score', 'alias_3': 'Desk'})

    data = client.get(f'/compare/data?ids={id2}&ids={id3}').json()
    assert data['matching_sensors'] is False
    assert data['canonical_sensors'] == []
    assert len(data['repeatability_diagnostics']['distinct_configurations']) == 2
    assert 'different canonical sensor' in data['unavailable_reason'].lower()


def test_compare_five_large_sixteen_sensor_recordings_stress(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'cmp_5_16.db'))
    client = TestClient(app)

    # 5 recordings, each with 16 sensors and 16,000 samples (1,000 per sensor)
    sids = []
    for rec in range(5):
        day = 15 + rec
        lines = ['entity_id,state,last_changed', f'input_select.csi_training_location,Lab,2026-12-{day:02d}T10:00:00Z']
        for i in range(1000):
            hh = 10 + (i // 3600)
            mm = (i % 3600) // 60
            ss = i % 60
            ts = f'2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}Z'
            for s_idx in range(1, 17):
                v = ((i + rec * 3 + s_idx) % 100) / 100.0
                lines.append(f'sensor.s{s_idx:02d}_movement_score,{v:.2f},{ts}')
        lines.append(f'input_select.csi_training_location,Not Training,2026-12-{day:02d}T12:00:00Z')
        payload = '\n'.join(lines).encode('utf-8')
        sids.append(int(_import_csv(client, f'Big16 {rec + 1}', payload).rsplit('/', 1)[-1]))

    query = '&'.join(f'ids={sid}' for sid in sids)
    tracemalloc.start()
    t0 = time.perf_counter()
    res = client.get(f'/compare/data?{query}')
    html_res = client.get(f'/compare?{query}')
    elapsed = time.perf_counter() - t0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert res.status_code == 200
    assert html_res.status_code == 200
    data = res.json()
    assert data['matching_sensors'] is True
    assert len(data['canonical_sensors']) == 16
    assert len(data['summaries']) == 5
    assert all(s['total_samples'] == 16000 for s in data['summaries'])
    assert peak_bytes < 128 * 1024 * 1024
    assert elapsed < 10.0
