import math
import sqlite3
import time
import tracemalloc
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from analysis import (
    MAX_SENSORS,
    MIN_PAIRED_BINS,
    MIN_SENSORS,
    analyze_experiment,
    pairwise_correlation,
    percentile_type7,
    summarize_points,
)
from app import CSRF, app


def _ts(sec):
    return datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc).timestamp() + sec


def test_descriptive_statistics_and_conventions():
    # Synthetic values [0.1, 0.2, 0.4, 0.8, 0.9]
    pts = [(_ts(i), v) for i, v in enumerate([0.1, 0.2, 0.4, 0.8, 0.9])]
    st = summarize_points(pts)
    assert st['count'] == 5
    assert st['min'] == pytest.approx(0.1)
    assert st['max'] == pytest.approx(0.9)
    assert st['mean'] == pytest.approx(0.48)
    assert st['median'] == pytest.approx(0.4)
    # Sample SD with n - 1 denominator: sqrt((( -0.38)^2 + (-0.28)^2 + (-0.08)^2 + 0.32^2 + 0.42^2) / 4)
    expected_sd = math.sqrt((0.38**2 + 0.28**2 + 0.08**2 + 0.32**2 + 0.42**2) / 4)
    assert st['std'] == pytest.approx(expected_sd)
    # Hyndman-Fan Type 7 percentiles for n=5 (h = p * 4):
    # p10: h=0.4 -> 0.1 + 0.4*(0.2-0.1) = 0.14
    # p25: h=1.0 -> 0.2
    # p75: h=3.0 -> 0.8
    # p90: h=3.6 -> 0.8 + 0.6*(0.9-0.8) = 0.86
    assert st['p10'] == pytest.approx(0.14)
    assert st['p25'] == pytest.approx(0.2)
    assert st['p75'] == pytest.approx(0.8)
    assert st['p90'] == pytest.approx(0.86)
    assert st['iqr'] == pytest.approx(0.6)
    assert st['first_ts'] == _ts(0)
    assert st['last_ts'] == _ts(4)
    assert percentile_type7([0.1, 0.2, 0.4, 0.8, 0.9], 0.5) == pytest.approx(0.4)


def test_empty_and_single_measurement_datasets():
    empty = summarize_points([])
    assert empty['count'] == 0
    for key in ('min', 'max', 'mean', 'median', 'std', 'p10', 'p25', 'p75', 'p90', 'iqr', 'first_ts', 'last_ts'):
        assert empty[key] is None

    single = summarize_points([(_ts(5), 0.0)])
    assert single['count'] == 1
    assert single['min'] == 0.0
    assert single['max'] == 0.0
    assert single['mean'] == 0.0
    assert single['median'] == 0.0
    assert single['std'] is None
    assert single['p10'] == 0.0
    assert single['p25'] == 0.0
    assert single['p75'] == 0.0
    assert single['p90'] == 0.0
    assert single['iqr'] == 0.0
    assert single['first_ts'] == _ts(5)
    assert single['last_ts'] == _ts(5)


def test_interval_boundaries_and_repeated_visits():
    entities = ['sensor.a_movement_score', 'sensor.b_movement_score', 'sensor.c_movement_score']
    # Closed intervals:
    # [0, 20): Room A (visit 1)
    # [20, 30): Not Training (inactive)
    # [30, 50): Room A (visit 2)
    # [50, 55): Room B (visit 3 - short < 10s, single visit)
    # [55, ...): Room C (unfinished trailing active label)
    labels = [
        (_ts(0), 'Room A'),
        (_ts(20), 'Not Training'),
        (_ts(30), 'Room A'),
        (_ts(50), 'Room B'),
        (_ts(55), 'Room C'),
    ]
    points = {
        entities[0]: [
            (_ts(0), 0.1),   # exactly at Room A start -> included in visit 1
            (_ts(10), 0.3),  # visit 1
            (_ts(20), 0.9),  # exactly at Not Training -> excluded from visit 1
            (_ts(35), 0.5),  # visit 2
            (_ts(45), 0.7),  # visit 2
            (_ts(52), 0.4),  # visit 3 (Room B)
            (_ts(55), 0.99), # exactly at Room C (unfinished) -> excluded from Room B & closed stats
        ],
        entities[1]: [
            (_ts(5), 0.2),
            (_ts(40), 0.6),
            # missing from Room B (visit 3)
        ],
        entities[2]: [
            (_ts(12), 0.3),
            (_ts(42), 0.8),
            (_ts(53), 0.5),
        ],
    }

    res = analyze_experiment(
        session_meta={'id': 1, 'name': 'Boundaries', 'imported': 'now', 'label_entity': 'input_select.csi_training_location', 'invalid': 0, 'ignored': 0},
        entities=entities,
        points_by_entity=points,
        labels=labels,
    )

    assert len(res['visits']) == 3
    locs = {loc['label']: loc for loc in res['locations']}
    assert set(locs) == {'Room A', 'Room B'}  # Room C unfinished excluded

    room_a = locs['Room A']
    assert room_a['visit_count'] == 2
    assert room_a['is_single_visit'] is False
    assert room_a['total_duration_s'] == pytest.approx(40.0)
    assert room_a['sensors'][entities[0]]['count'] == 4  # 0.1, 0.3, 0.5, 0.7
    assert room_a['sensors'][entities[0]]['mean'] == pytest.approx(0.4)
    # Across-visit means for entity 0: visit 1 mean=0.2, visit 2 mean=0.6 -> SD = sqrt(((-0.2)^2 + 0.2^2)/1) = sqrt(0.08)
    var_a0 = room_a['across_visit_variability'][entities[0]]
    assert var_a0['contributing_visits'] == 2
    assert var_a0['mean_min'] == pytest.approx(0.2)
    assert var_a0['mean_max'] == pytest.approx(0.6)
    assert var_a0['mean_std'] == pytest.approx(math.sqrt(0.08))

    room_b = locs['Room B']
    assert room_b['visit_count'] == 1
    assert room_b['is_single_visit'] is True
    assert room_b['sensors'][entities[1]]['count'] == 0
    assert room_b['sensors'][entities[1]]['mean'] is None

    diag = res['diagnostics']
    assert diag['carried_forward_initial_label']['label'] == 'Room A'
    assert diag['unfinished_trailing_label']['label'] == 'Room C'
    assert len(diag['short_visits']) == 1 and diag['short_visits'][0]['label'] == 'Room B'
    assert len(diag['incomplete_visits']) == 1 and entities[1] in diag['incomplete_visits'][0]['missing_sensors']
    low_labels = {l['label'] for l in diag['low_repeat_locations']}
    assert {'Room A', 'Room B'} <= low_labels  # Room A has <10 samples per sensor, Room B single visit


def test_asynchronous_correlation_alignment_and_thresholds():
    entities = ['s1', 's2', 's3']
    # Build 25 co-occurring 1-second bins for s1 and s2 with asynchronous timestamps inside each second
    # s1 has 2 readings in second 0 (0.1 and 0.3 -> bin mean 0.2), plus extra unaligned bins (100..110)
    # s2 has staggered timestamps (t + 0.4s) matching s1 linearly (r == +1.0 over paired bins)
    # s3 has 25 bins with constant value 0.5
    s1_pts = [(_ts(0) + 0.1, 0.1), (_ts(0) + 0.8, 0.3)]
    s2_pts = [(_ts(0) + 0.4, 0.2)]
    for k in range(1, 25):
        v = k / 30.0
        s1_pts.append((_ts(k) + 0.15, v))
        s2_pts.append((_ts(k) + 0.75, v))
    # Unpaired bins for s1 only (should not be zero-filled or carried forward)
    for k in range(100, 110):
        s1_pts.append((_ts(k) + 0.2, 0.99))

    s3_pts = [(_ts(k) + 0.5, 0.5) for k in range(25)]

    corr = pairwise_correlation({'s1': s1_pts, 's2': s2_pts, 's3': s3_pts}, entities)
    assert corr['min_paired_bins'] == MIN_PAIRED_BINS
    c12 = corr['matrix'][0][1]
    assert c12['status'] == 'ok'
    assert c12['pairs'] == 25
    assert c12['r'] == pytest.approx(1.0)

    c13 = corr['matrix'][0][2]
    assert c13['status'] == 'unavailable'
    assert c13['reason'] == 'constant_values'
    assert c13['r'] is None

    # Insufficient paired bins (< 20)
    sparse = pairwise_correlation(
        {'s1': [(_ts(i), i / 20.0) for i in range(10)], 's2': [(_ts(i), i / 20.0) for i in range(10)]},
        ['s1', 's2'],
    )
    assert sparse['matrix'][0][1]['status'] == 'unavailable'
    assert sparse['matrix'][0][1]['reason'] == 'insufficient_pairs'
    assert sparse['matrix'][0][1]['pairs'] == 10
    assert sparse['matrix'][0][1]['r'] is None


def test_diagnostics_gaps_duplicates_and_overlapping_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    csv_1 = b'''entity_id,state,last_changed
input_select.csi_training_location,Not Training,2026-12-23T12:00:00Z
sensor.a_movement_score,0.20,2026-12-23T12:00:01Z
sensor.a_movement_score,0.20,2026-12-23T12:00:01Z
sensor.a_movement_score,0.80,2026-12-23T12:00:01Z
sensor.a_movement_score,0.50,2026-12-23T12:01:00Z
sensor.b_movement_score,0.30,2026-12-23T12:00:05Z
sensor.c_movement_score,0.40,2026-12-23T12:00:06Z
'''
    # Overlapping time window with matching 3 sensor entities
    csv_2 = b'''entity_id,state,last_changed
input_select.csi_training_location,Not Training,2026-12-23T12:00:30Z
sensor.a_movement_score,0.25,2026-12-23T12:00:31Z
sensor.b_movement_score,0.35,2026-12-23T12:00:32Z
sensor.c_movement_score,0.45,2026-12-23T12:00:33Z
'''
    r1 = client.post('/import', data={'name': 'Session One', 'consent': 'yes', 'token': CSRF}, files={'file': ('s1.csv', csv_1, 'text/csv')}, follow_redirects=False)
    r2 = client.post('/import', data={'name': 'Session Two', 'consent': 'yes', 'token': CSRF}, files={'file': ('s2.csv', csv_2, 'text/csv')}, follow_redirects=False)
    u1 = r1.headers['location']
    u2 = r2.headers['location']

    a1 = client.get(f'{u1}/analysis').json()
    diag1 = a1['diagnostics']
    sa_diag = diag1['per_sensor']['sensor.a_movement_score']
    assert sa_diag['duplicate_timestamps'] == 2
    assert sa_diag['conflicting_duplicates'] == 1
    assert sa_diag['extended_gap_count'] == 1  # 59s > 30s
    assert len(diag1['overlapping_sessions']) == 1
    assert diag1['overlapping_sessions'][0]['name'] == 'Session Two'

    a2 = client.get(f'{u2}/analysis').json()
    assert len(a2['diagnostics']['overlapping_sessions']) == 1
    assert a2['diagnostics']['overlapping_sessions'][0]['name'] == 'Session One'


def test_sensor_aliases_persistence_escaping_and_csrf(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    csv_data = b'''entity_id,state,last_changed
input_select.csi_training_location,Zone 1,2026-12-23T12:00:00Z
sensor.alpha_movement_score,0.2,2026-12-23T12:00:01Z
sensor.beta_movement_score,0.4,2026-12-23T12:00:02Z
sensor.gamma_movement_score,0.6,2026-12-23T12:00:03Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:20Z
'''
    r = client.post('/import', data={'name': 'Alias Exp', 'consent': 'yes', 'token': CSRF}, files={'file': ('a.csv', csv_data, 'text/csv')}, follow_redirects=False)
    url = r.headers['location']

    # CSRF rejected
    bad_csrf = client.post(f'{url}/aliases', data={'token': 'wrong', 'entity_1': 'sensor.alpha_movement_score', 'alias_1': 'West'})
    assert bad_csrf.status_code == 403

    # Unknown entity rejected
    bad_ent = client.post(f'{url}/aliases', data={'token': CSRF, 'entity_1': 'sensor.unknown_movement_score', 'alias_1': 'West'})
    assert bad_ent.status_code == 400

    # Too-long alias rejected
    too_long = client.post(f'{url}/aliases', data={'token': CSRF, 'entity_1': 'sensor.alpha_movement_score', 'alias_1': 'X' * 51})
    assert too_long.status_code == 400

    # Save valid alias (including HTML special chars to test safe escaping)
    ok = client.post(
        f'{url}/aliases',
        data={
            'token': CSRF,
            'entity_1': 'sensor.alpha_movement_score',
            'alias_1': 'East <Wall>',
            'entity_2': 'sensor.beta_movement_score',
            'alias_2': 'North Corner',
            'entity_3': 'sensor.gamma_movement_score',
            'alias_3': '',
        },
        follow_redirects=False,
    )
    assert ok.status_code == 303

    html_resp = client.get(url)
    assert html_resp.status_code == 200
    assert 'East &lt;Wall&gt;' in html_resp.text
    assert 'East <Wall>' not in html_resp.text
    assert 'sensor.alpha_movement_score' in html_resp.text
    assert '/static/analysis.js' in html_resp.text

    tl = client.get(f'{url}/timeline').json()
    assert [s['display_name'] for s in tl['series']] == ['East <Wall>', 'North Corner', 'Node 3']

    an = client.get(f'{url}/analysis').json()
    assert [s['display_name'] for s in an['sensors']] == ['East <Wall>', 'North Corner', 'Node 3']

    # Clearing alias reverts to Node 1
    client.post(
        f'{url}/aliases',
        data={'token': CSRF, 'entity_1': 'sensor.alpha_movement_score', 'alias_1': ''},
        follow_redirects=False,
    )
    an2 = client.get(f'{url}/analysis').json()
    assert an2['sensors'][0]['display_name'] == 'Node 1'


def test_v01_database_backward_compatibility(tmp_path, monkeypatch):
    # Create a pre-0.2B SQLite database containing ONLY v0.1 tables (no sensor_aliases)
    db_path = tmp_path / 'v01_legacy.sqlite3'
    conn = sqlite3.connect(db_path)
    conn.executescript('''
        CREATE TABLE sessions(id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, imported TEXT NOT NULL, label_entity TEXT NOT NULL, invalid INTEGER NOT NULL, ignored INTEGER NOT NULL);
        CREATE TABLE samples(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, entity TEXT NOT NULL, ts REAL NOT NULL, score REAL NOT NULL);
        CREATE INDEX sample_lookup ON samples(session_id, entity, ts);
        CREATE TABLE labels(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, ts REAL NOT NULL, room TEXT NOT NULL);
    ''')
    t0 = _ts(0)
    conn.execute("INSERT INTO sessions VALUES(1, 'Legacy v0.1', 'abc123', '2026-12-23 12:00 UTC', 'input_select.csi_training_location', 0, 0)")
    conn.execute("INSERT INTO samples VALUES(1, 'sensor.n1_movement_score', ?, 0.25)", (t0 + 1,))
    conn.execute("INSERT INTO samples VALUES(1, 'sensor.n2_movement_score', ?, 0.50)", (t0 + 2,))
    conn.execute("INSERT INTO samples VALUES(1, 'sensor.n3_movement_score', ?, 0.75)", (t0 + 3,))
    conn.execute("INSERT INTO labels VALUES(1, ?, 'Study')", (t0,))
    conn.execute("INSERT INTO labels VALUES(1, ?, 'Not Training')", (t0 + 10,))
    conn.commit()
    conn.close()

    monkeypatch.setenv('CSI_DB', str(db_path))
    client = TestClient(app)

    assert client.get('/sessions/1').status_code == 200
    assert client.get('/sessions/1/timeline').status_code == 200
    an = client.get('/sessions/1/analysis')
    assert an.status_code == 200
    assert an.json()['sensors'][0]['overall']['mean'] == pytest.approx(0.25)
    assert client.get('/static/analysis.js').status_code == 200


def test_analysis_near_import_limit_performance(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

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
    lines.append('input_select.csi_training_location,Not Training,2026-12-23T21:00:00Z')
    payload = '\n'.join(lines).encode('utf-8')

    r = client.post('/import', data={'name': '90k Analysis', 'consent': 'yes', 'token': CSRF}, files={'file': ('90k.csv', payload, 'text/csv')}, follow_redirects=False)
    url = r.headers['location']

    start_t = time.perf_counter()
    an_resp = client.get(f'{url}/analysis')
    elapsed = time.perf_counter() - start_t
    assert an_resp.status_code == 200
    an = an_resp.json()
    # Analysis must use original SQLite rows (30,000 per sensor), never downsampled data
    assert all(s['overall']['count'] == 30000 for s in an['sensors'])
    assert an['correlations']['overall']['matrix'][0][1]['status'] == 'ok'
    assert elapsed < 5.0


def test_sample_sd_extreme_bounds_0_and_1():
    # For [0, 1], Bessel-corrected sample SD is 1 / sqrt(2) ~= 0.707107 (> 0.50)
    st = summarize_points([(_ts(0), 0.0), (_ts(1), 1.0)])
    assert st['count'] == 2
    assert st['mean'] == pytest.approx(0.5)
    assert st['std'] == pytest.approx(math.sqrt(0.5))
    assert st['std'] > 0.5


def test_fractional_second_boundaries_and_cross_visit_correlation_isolation():
    entities = ['s1', 's2', 's3']
    # Fractional-second boundaries:
    # Visit 1 (Room A): [10.0, 10.4) -> s1 @ 10.2
    # Inactive:         [10.4, 10.7)
    # Visit 2 (Room A): [10.7, 35.0) -> s2 @ 10.8 (same integer second 10 as s1 @ 10.2!)
    #                                   plus 19 genuine paired bins at seconds 11..29
    # Room B:           [35.0, 35.4) -> s1 @ 35.2
    # Visit 3 (Room A): [35.4, 36.0) -> s2 @ 35.7 (same integer second 35 as Room B's s1 @ 35.2!)
    labels = [
        (_ts(10.0), 'Room A'),
        (_ts(10.4), 'Not Training'),
        (_ts(10.7), 'Room A'),
        (_ts(35.0), 'Room B'),
        (_ts(35.4), 'Room A'),
        (_ts(36.0), 'Not Training'),
    ]
    s1_pts = [(_ts(10.2), 0.99), (_ts(35.2), 0.99)]
    s2_pts = [(_ts(10.8), 0.01), (_ts(35.7), 0.01)]
    for sec in range(11, 30):  # 19 genuine paired seconds inside Visit 2
        val = (sec - 10) / 25.0
        s1_pts.append((_ts(sec + 0.1), val))
        s2_pts.append((_ts(sec + 0.6), val))
    s3_pts = [(_ts(15.3), 0.5)]

    res = analyze_experiment(
        session_meta={'id': 1, 'name': 'Fractional', 'imported': 'now', 'label_entity': 'input_select.csi_training_location', 'invalid': 0, 'ignored': 0},
        entities=entities,
        points_by_entity={'s1': s1_pts, 's2': s2_pts, 's3': s3_pts},
        labels=labels,
    )

    room_a_corr = res['correlations']['by_location']['Room A']
    cell = room_a_corr['matrix'][0][1]
    # Only the 19 genuine same-visit bins pair; neither second 10 (cross-visit) nor second 35 (Room B vs Room A) pairs
    assert cell['pairs'] == 19
    assert cell['status'] == 'unavailable'
    assert cell['reason'] == 'insufficient_pairs'


def test_alias_retained_independently_of_experiment_deletion(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)

    csv_1 = b'''entity_id,state,last_changed
input_select.csi_training_location,Room 1,2026-12-23T12:00:00Z
sensor.alpha_movement_score,0.2,2026-12-23T12:00:01Z
sensor.beta_movement_score,0.4,2026-12-23T12:00:02Z
sensor.gamma_movement_score,0.6,2026-12-23T12:00:03Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:10Z
'''
    csv_2 = b'''entity_id,state,last_changed
input_select.csi_training_location,Room 2,2026-12-24T12:00:00Z
sensor.alpha_movement_score,0.3,2026-12-24T12:00:01Z
sensor.beta_movement_score,0.5,2026-12-24T12:00:02Z
sensor.gamma_movement_score,0.7,2026-12-24T12:00:03Z
input_select.csi_training_location,Not Training,2026-12-24T12:00:10Z
'''
    r1 = client.post('/import', data={'name': 'Exp 1', 'consent': 'yes', 'token': CSRF}, files={'file': ('e1.csv', csv_1, 'text/csv')}, follow_redirects=False)
    u1 = r1.headers['location']
    client.post(f'{u1}/aliases', data={'token': CSRF, 'entity_1': 'sensor.alpha_movement_score', 'alias_1': 'Hallway Sensor'}, follow_redirects=False)

    # Delete Exp 1
    assert client.post(f'{u1}/delete', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303

    # Import Exp 2 sharing the same canonical entity ID -> alias is retained globally
    r2 = client.post('/import', data={'name': 'Exp 2', 'consent': 'yes', 'token': CSRF}, files={'file': ('e2.csv', csv_2, 'text/csv')}, follow_redirects=False)
    u2 = r2.headers['location']
    an2 = client.get(f'{u2}/analysis').json()
    assert an2['sensors'][0]['display_name'] == 'Hallway Sensor'


def test_single_sensor_analysis_and_unavailable_correlation():
    entities = ['sensor.solo_movement_score']
    labels = [
        (_ts(0), 'Desk'),
        (_ts(30), 'Not Training'),
    ]
    pts = [(_ts(i) + 0.2, (i % 10) / 10.0) for i in range(1, 28)]
    res = analyze_experiment(
        session_meta={'id': 1, 'name': 'Solo', 'imported': 'now', 'label_entity': 'input_select.csi_training_location', 'invalid': 0, 'ignored': 0},
        entities=entities,
        points_by_entity={entities[0]: pts},
        labels=labels,
    )
    assert res['sensor_count'] == 1
    assert len(res['sensors']) == 1
    assert res['sensors'][0]['overall']['count'] == 27
    assert res['locations'][0]['sensors'][entities[0]]['count'] == 27

    overall_corr = res['correlations']['overall']
    assert overall_corr['available'] is False
    assert overall_corr['matrix'] == []
    assert 'at least 2' in overall_corr['unavailable_reason']

    desk_corr = res['correlations']['by_location']['Desk']
    assert desk_corr['available'] is False
    assert desk_corr['matrix'] == []


@pytest.mark.parametrize('n_sensors', [6, 16])
def test_n_by_n_correlation_dimensions_symmetry_and_missing_sensors(n_sensors):
    entities = [f'sensor.n{i:02d}_movement_score' for i in range(1, n_sensors + 1)]
    labels = [
        (_ts(0), 'Room A'),
        (_ts(35), 'Room B'),
        (_ts(55), 'Not Training'),
    ]
    points = {}
    for idx, e in enumerate(entities):
        pts = [(_ts(sec) + (idx * 0.03), ((sec + idx) % 20) / 20.0) for sec in range(1, 26)]
        # Omit last sensor from Room B to verify missing-sensor tracking in large configurations
        if idx < n_sensors - 1:
            pts.append((_ts(40) + idx * 0.02, 0.4))
        points[e] = pts

    res = analyze_experiment(
        session_meta={'id': 1, 'name': f'{n_sensors}s', 'imported': 'now', 'label_entity': 'input_select.csi_training_location', 'invalid': 0, 'ignored': 0},
        entities=entities,
        points_by_entity=points,
        labels=labels,
    )
    assert res['sensor_count'] == n_sensors
    overall = res['correlations']['overall']
    assert overall['available'] is True
    mat = overall['matrix']
    assert len(mat) == n_sensors
    assert all(len(row) == n_sensors for row in mat)
    for i in range(n_sensors):
        assert mat[i][i]['r'] == pytest.approx(1.0)
        for j in range(i + 1, n_sensors):
            assert mat[i][j] == mat[j][i]
            assert mat[i][j]['status'] == 'ok'
            expected_pairs = 26 if j < n_sensors - 1 else 25
            assert mat[i][j]['pairs'] == expected_pairs

    locs = {l['label']: l for l in res['locations']}
    assert locs['Room B']['sensors'][entities[-1]]['count'] == 0
    assert entities[-1] in res['diagnostics']['incomplete_visits'][0]['missing_sensors']


def test_fractional_second_isolation_with_six_sensors():
    entities = [f's{i}' for i in range(1, 7)]
    labels = [
        (_ts(10.0), 'Room A'),
        (_ts(10.4), 'Not Training'),
        (_ts(10.7), 'Room A'),
        (_ts(35.0), 'Not Training'),
    ]
    pts = {e: [] for e in entities}
    pts['s1'].append((_ts(10.2), 0.95))
    pts['s6'].append((_ts(10.8), 0.05))
    for sec in range(11, 30):  # 19 genuine paired seconds
        v = (sec - 10) / 25.0
        for idx, e in enumerate(entities):
            pts[e].append((_ts(sec) + 0.05 * (idx + 1), v))

    res = analyze_experiment(
        session_meta={'id': 1, 'name': 'Frac6', 'imported': 'now', 'label_entity': 'input_select.csi_training_location', 'invalid': 0, 'ignored': 0},
        entities=entities,
        points_by_entity=pts,
        labels=labels,
    )
    corr_a = res['correlations']['by_location']['Room A']
    assert len(corr_a['matrix']) == 6
    # Cross-visit second 10 must NOT pair s1 and s6; only 19 pairs -> unavailable
    assert corr_a['matrix'][0][5]['pairs'] == 19
    assert corr_a['matrix'][0][5]['status'] == 'unavailable'
    assert corr_a['matrix'][0][5]['reason'] == 'insufficient_pairs'


def test_alias_persistence_across_variable_sensor_counts(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'alias_var.db'))
    client = TestClient(app)

    csv_6 = [
        'entity_id,state,last_changed',
        'input_select.csi_training_location,Hall,2026-12-23T12:00:00Z',
    ] + [
        f'sensor.n{i:02d}_movement_score,0.{i},2026-12-23T12:00:0{i}Z'
        for i in range(1, 7)
    ] + ['input_select.csi_training_location,Not Training,2026-12-23T12:00:20Z']

    csv_1 = b'''entity_id,state,last_changed
input_select.csi_training_location,Hall,2026-12-24T12:00:00Z
sensor.n03_movement_score,0.55,2026-12-24T12:00:01Z
input_select.csi_training_location,Not Training,2026-12-24T12:00:20Z
'''
    u6 = client.post('/import', data={'name': '6s', 'consent': 'yes', 'token': CSRF}, files={'file': ('6s.csv', '\n'.join(csv_6).encode('utf-8'), 'text/csv')}, follow_redirects=False).headers['location']
    client.post(f'{u6}/aliases', data={'token': CSRF, 'entity_3': 'sensor.n03_movement_score', 'alias_3': 'Center Desk'}, follow_redirects=False)

    u1 = client.post('/import', data={'name': '1s', 'consent': 'yes', 'token': CSRF}, files={'file': ('1s.csv', csv_1, 'text/csv')}, follow_redirects=False).headers['location']
    an1 = client.get(f'{u1}/analysis').json()
    assert an1['sensors'][0]['display_name'] == 'Center Desk'


@pytest.mark.parametrize('sensor_count,rows_per_sensor', [
    (1, 90000),
    (3, 30000),
    (6, 15000),
    (16, 6000),  # 96,000 sample rows (near 100,000-row limit) + 16x16 correlation matrix
])
def test_stress_variable_sensor_counts_and_peak_memory(tmp_path, monkeypatch, sensor_count, rows_per_sensor):
    monkeypatch.setenv('CSI_DB', str(tmp_path / f'stress_{sensor_count}.db'))
    client = TestClient(app)

    lines = ['entity_id,state,last_changed', 'input_select.csi_training_location,Lab,2026-12-23T00:00:00Z']
    for i in range(rows_per_sensor):
        hh = (i // 3600) % 24
        mm = (i % 3600) // 60
        ss = i % 60
        ts = f'2026-12-23T{hh:02d}:{mm:02d}:{ss:02d}Z'
        for s_idx in range(1, sensor_count + 1):
            v = ((i + s_idx * 7) % 100) / 100.0
            lines.append(f'sensor.s{s_idx:02d}_movement_score,{v:.2f},{ts}')
    lines.append('input_select.csi_training_location,Not Training,2026-12-24T23:59:59Z')
    payload = '\n'.join(lines).encode('utf-8')
    assert len(payload) < 5 * 1024 * 1024

    tracemalloc.start()
    t0 = time.perf_counter()
    imp = client.post(
        '/import',
        data={'name': f'Stress {sensor_count}s', 'consent': 'yes', 'token': CSRF},
        files={'file': ('stress.csv', payload, 'text/csv')},
        follow_redirects=False,
    )
    assert imp.status_code == 303
    url = imp.headers['location']

    an_resp = client.get(f'{url}/analysis')
    tl_resp = client.get(f'{url}/timeline')
    elapsed = time.perf_counter() - t0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert an_resp.status_code == 200
    assert tl_resp.status_code == 200
    an = an_resp.json()
    assert an['sensor_count'] == sensor_count
    assert sum(s['overall']['count'] for s in an['sensors']) == sensor_count * rows_per_sensor
    if sensor_count == 1:
        assert an['correlations']['overall']['available'] is False
    else:
        assert len(an['correlations']['overall']['matrix']) == sensor_count
    # Peak Python allocation well below 256 MiB container limit and bounded runtime
    assert peak_bytes < 128 * 1024 * 1024
    assert elapsed < 15.0

