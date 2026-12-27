"""Comprehensive automated tests for Phase 0.3C explicit experimental recording."""
from __future__ import annotations

import json
import sqlite3
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import home_assistant as ha
from app import CSRF, app, db, persist_experiment, reset_ha_test_state
from recording import (
    STATE_DISCARDED,
    STATE_IDLE,
    STATE_INTERRUPTED,
    STATE_RECORDING,
    STATE_SAVED,
    STATE_STOPPED,
    RecordingError,
    RecordingManager,
)
from tests.test_home_assistant import (
    MockHAServer,
    _clean_ha_state,  # noqa: F401 - autouse fixture imported for isolation
    _create_test_ca_and_certs,
    _make_sample_states,
    _write_token_file,
)


def _seed_saved_config(
    client: TestClient,
    monkeypatch,
    tmp_path: Path,
    srv: MockHAServer,
    *,
    sensors: list[str],
    label_entity: str = 'input_select.csi_training_location',
    token: str = 'rec-secret-token',
    ca_file: Path | None = None,
) -> Path:
    token_file = _write_token_file(tmp_path, token=token)
    monkeypatch.setenv(ha.ENV_HA_URL, f'https://127.0.0.1:{srv.port}' if ca_file else f'http://127.0.0.1:{srv.port}')
    monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))
    if ca_file is not None:
        monkeypatch.setenv(ha.ENV_HA_CA_FILE, str(ca_file))
    else:
        monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LOOPBACK, '1')

    assert client.post('/connections/discover', data={'token': CSRF}, follow_redirects=False).status_code == 303
    assert client.post(
        '/connections/config/save',
        data={'token': CSRF, 'sensors': sensors, 'label_entity': label_entity},
        follow_redirects=False,
    ).status_code == 303
    return token_file


def _default_snapshot(sensors: list[str], helper: str = 'input_select.csi_training_location', helper_state: str = 'Not Training') -> dict:
    snap = {
        e: {'s': '0.15', 'a': {'friendly_name': e}, 'lc': 1798027200.0}
        for e in sensors
    }
    snap[helper] = {'s': helper_state, 'a': {'options': ['Not Training', 'Studio', 'Hall']}, 'lc': 1798027200.0}
    return snap


def test_recording_preflight_consent_and_config_checks(tmp_path, monkeypatch):
    client = TestClient(app)

    # 1. Idle state makes zero HA calls
    idle_page = client.get('/record')
    assert idle_page.status_code == 200
    assert 'Idle' in idle_page.text
    assert client.get('/record/status').json()['status'] == STATE_IDLE

    # 2. Missing saved configuration -> 400
    r_nocfg = client.post('/record/start', data={'name': 'Exp 1', 'consent': 'yes', 'token': CSRF})
    assert r_nocfg.status_code == 400

    # 3. Missing consent or invalid name -> 400
    assert client.post('/record/start', data={'name': 'Exp 1', 'token': CSRF}).status_code == 400
    assert client.post('/record/start', data={'name': '   ', 'consent': 'yes', 'token': CSRF}).status_code == 400
    assert client.post('/record/start', data={'name': 'X' * 101, 'consent': 'yes', 'token': CSRF}).status_code == 400

    # 4. Seed saved config for 2 sensors
    sensors = ['sensor.synth_01_movement_score', 'sensor.synth_02_movement_score']
    states = _make_sample_states(sensor_count=2, helper_count=1)
    with MockHAServer(expected_token='preflight-tok', states_payload=states) as srv:
        _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='preflight-tok')

        # 4a. Endpoint mismatch -> 400 without connecting
        conns_before = srv.connections
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv.port + 1}')
        assert client.post('/record/start', data={'name': 'Mismatch', 'consent': 'yes', 'token': CSRF}).status_code == 400
        assert srv.connections == conns_before

        # Restore URL and test snapshot-level preflight rejections
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv.port}')

        # 4b. Helper active ('Studio') instead of 'Not Training' -> 400
        srv.initial_snapshot = _default_snapshot(sensors, helper_state='Studio')
        r_active = client.post('/record/start', data={'name': 'Bad Helper', 'consent': 'yes', 'token': CSRF})
        assert r_active.status_code == 400
        assert 'Not Training' in r_active.text

        # 4c. Helper unavailable -> 400
        srv.initial_snapshot = _default_snapshot(sensors, helper_state='unavailable')
        assert client.post('/record/start', data={'name': 'Unavail Helper', 'consent': 'yes', 'token': CSRF}).status_code == 400

        # 4d. Selected sensor unavailable -> 400
        snap_unavail_s = _default_snapshot(sensors)
        snap_unavail_s[sensors[1]]['s'] = 'unavailable'
        srv.initial_snapshot = snap_unavail_s
        assert client.post('/record/start', data={'name': 'Unavail Sensor', 'consent': 'yes', 'token': CSRF}).status_code == 400

        # 4e. Selected sensor invalid score -> 400
        snap_bad_score = _default_snapshot(sensors)
        snap_bad_score[sensors[0]]['s'] = '1.8'
        srv.initial_snapshot = snap_bad_score
        assert client.post('/record/start', data={'name': 'Bad Score', 'consent': 'yes', 'token': CSRF}).status_code == 400

        # 4f. Missing sensor from snapshot -> 400
        snap_missing = _default_snapshot([sensors[0]])
        srv.initial_snapshot = snap_missing
        assert client.post('/record/start', data={'name': 'Missing Sensor', 'consent': 'yes', 'token': CSRF}).status_code == 400

        # 4g. subscribe_entities rejected by server (must NOT fall back to subscribe_events) -> 400
        srv.initial_snapshot = _default_snapshot(sensors)
        srv.subscription_mode = 'reject_subscription'
        r_rej = client.post('/record/start', data={'name': 'Sub Rejected', 'consent': 'yes', 'token': CSRF})
        assert r_rej.status_code == 400
        assert 'subscribe_events' not in srv.commands_received
        assert client.get('/record/status').json()['status'] == STATE_IDLE


def test_full_recording_deltas_semantics_finalization_and_analysis(tmp_path, monkeypatch):
    sensors = ['sensor.synth_01_movement_score', 'sensor.synth_02_movement_score']
    states = _make_sample_states(sensor_count=2, helper_count=1)
    snap = _default_snapshot(sensors)
    snap[sensors[0]]['s'] = '0.99'  # Initial snapshot score must NEVER be counted!

    with MockHAServer(
        expected_token='rec-flow-tok',
        states_payload=states,
        initial_snapshot=snap,
        ha_version='2026.12.rec',
    ) as srv:
        client = TestClient(app)
        _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='rec-flow-tok')

        # Set a global alias for sensor_01 to verify alias display in /record
        csv_seed = b'entity_id,state,last_changed\ninput_select.csi_training_location,Office,2026-12-23T10:00:00Z\nsensor.synth_01_movement_score,0.1,2026-12-23T10:00:01Z\ninput_select.csi_training_location,Not Training,2026-12-23T10:00:05Z\n'
        imp_url = client.post('/import', data={'name': 'Alias Seed', 'consent': 'yes', 'token': CSRF}, files={'file': ('seed.csv', csv_seed, 'text/csv')}, follow_redirects=False).headers['location']
        client.post(f'{imp_url}/aliases', data={'token': CSRF, 'entity_1': sensors[0], 'alias_1': 'Entry Sensor'}, follow_redirects=False)

        # Start recording
        start_resp = client.post('/record/start', data={'name': '<b>Live Run 1</b>', 'consent': 'yes', 'token': CSRF}, follow_redirects=False)
        assert start_resp.status_code == 303
        assert srv.in_handler_event.wait(timeout=3.0)
        assert srv.subscription_entity_ids[-1] == sensors + ['input_select.csi_training_location']

        # Initial snapshot excluded: sample_count == 0
        st0 = client.get('/record/status').json()
        assert st0['status'] == STATE_RECORDING
        assert st0['sample_count'] == 0
        assert st0['label_count'] == 0
        assert st0['current_label'] == 'Not Training'

        # Prominent active banner on other pages + conflicting HA ops blocked (409)
        home_active = client.get('/')
        assert 'Recording active' in home_active.text
        assert client.post('/connections/test', data={'token': CSRF}).status_code == 409
        assert client.post('/connections/discover', data={'token': CSRF}).status_code == 409
        assert client.post('/connections/config/save', data={'token': CSRF, 'sensors': sensors, 'label_entity': 'input_select.csi_training_location'}).status_code == 409
        assert client.post('/connections/config/clear', data={'token': CSRF}).status_code == 409

        # Concurrent start rejected (409)
        assert client.post('/record/start', data={'name': 'Second', 'consent': 'yes', 'token': CSRF}).status_code == 409

        # Push valid deltas, fractional timestamps, attribute-only updates, invalid scores, duplicates, conflicting, out-of-order, unavailable, unrelated entity
        t_base = 1798027300.0
        srv.push_event({'c': {'input_select.csi_training_location': {'+': {'s': 'Studio', 'lc': t_base + 0.125}}}})
        srv.push_event({'c': {sensors[0]: {'+': {'s': '0.25', 'lc': t_base + 1.25}}}})
        srv.push_event({'c': {sensors[1]: {'+': {'s': '0.75', 'lc': t_base + 2.5}}}})
        # Attribute-only update (no 's') -> must be ignored, not counted
        srv.push_event({'c': {sensors[0]: {'+': {'a': {'rssi': -45}, 'lu': t_base + 2.9}}}})
        # Duplicate exact (ts, val)
        srv.push_event({'c': {sensors[0]: {'+': {'s': '0.25', 'lc': t_base + 1.25}}}})
        # Conflicting (same ts, different val)
        srv.push_event({'c': {sensors[0]: {'+': {'s': '0.50', 'lc': t_base + 1.25}}}})
        # Out-of-order valid event (ts < last_ts but distinct ts)
        srv.push_event({'c': {sensors[0]: {'+': {'s': '0.30', 'lc': t_base + 0.75}}}})
        # Invalid score & missing lc
        srv.push_event({'c': {sensors[1]: {'+': {'s': '1.5', 'lc': t_base + 3.0}}}})
        srv.push_event({'c': {sensors[1]: {'+': {'s': '0.4'}}}})  # missing lc
        # Temporary sensor unavailable + removed, then recovery
        srv.push_event({'c': {sensors[1]: {'+': {'s': 'unavailable', 'lc': t_base + 4.0}}}})
        srv.push_event({'r': [sensors[1]]})
        srv.push_event({'a': {sensors[1]: {'s': '0.60', 'lc': t_base + 5.0}}})
        # Unrelated entity pushed by server -> ignored
        srv.push_event({'c': {'person.unrelated': {'+': {'s': 'away', 'lc': t_base + 5.5}}}})
        # Close label back to Not Training
        srv.push_event({'c': {'input_select.csi_training_location': {'+': {'s': 'Not Training', 'lc': t_base + 12.125}}}})

        # Poll /record/status until all 4 samples + 2 label changes are ingested (polling makes 0 HA connections)
        conns_before_poll = srv.connections
        for _ in range(40):
            st = client.get('/record/status').json()
            if st['sample_count'] == 4 and st['label_count'] == 2:
                break
            time.sleep(0.05)
        assert srv.connections == conns_before_poll

        assert st['sample_count'] == 4  # 0.25, 0.75, 0.30, 0.60 (snapshot 0.99 & attr-only excluded)
        assert st['label_count'] == 2
        assert st['current_label'] == 'Not Training'
        assert st['duplicate_events'] == 2
        assert st['out_of_order_events'] == 1
        assert st['invalid_events'] == 3  # conflicting + 1.5 + missing lc
        assert st['unavailable_events'] == 2  # unavailable + removed
        assert st['ignored_events'] == 1

        # Refresh /record page while active must not disrupt recording
        rec_page = client.get('/record')
        assert rec_page.status_code == 200
        assert 'Entry Sensor' in rec_page.text
        assert '&lt;b&gt;Live Run 1&lt;/b&gt;' in rec_page.text
        assert client.get('/static/record.js').status_code == 200

        # Stop recording cleanly -> sends unsubscribe_events and closes socket
        stop_resp = client.post('/record/stop', data={'token': CSRF}, follow_redirects=False)
        assert stop_resp.status_code == 303
        assert srv.unsubscribed_count >= 1

        # Push late event after stop -> must NOT be recorded
        srv.push_event({'c': {sensors[0]: {'+': {'s': '0.91', 'lc': t_base + 99.0}}}})
        time.sleep(0.05)

        stopped_st = client.get('/record/status').json()
        assert stopped_st['status'] == STATE_STOPPED
        assert stopped_st['sample_count'] == 4
        rid = stopped_st['recording_id']

        # Save finalized experiment
        save_resp = client.post(f'/record/{rid}/save', data={'token': CSRF}, follow_redirects=False)
        assert save_resp.status_code == 303
        saved_st = client.get('/record/status').json()
        assert saved_st['status'] == STATE_SAVED
        sid = saved_st['finalized_session_id']
        assert sid is not None

        # Duplicate finalization must fail (409)
        assert client.post(f'/record/{rid}/save', data={'token': CSRF}).status_code == 409

        # Verify finalized experiment works across session page, timeline, analysis, and /compare
        sess_page = client.get(f'/sessions/{sid}')
        assert sess_page.status_code == 200
        assert 'Direct HA recording' in sess_page.text
        assert 'Studio' in sess_page.text
        assert 'Entry Sensor' in sess_page.text

        tl = client.get(f'/sessions/{sid}/timeline').json()
        assert tl['total_samples'] == 4
        pts0 = tl['series'][0]['points']
        assert pts0 == [[t_base + 0.75, 0.3], [t_base + 1.25, 0.25]]  # fractional precision preserved & sorted

        an = client.get(f'/sessions/{sid}/analysis').json()
        assert an['sensor_count'] == 2
        assert len(an['visits']) == 1
        assert pytest.approx(an['visits'][0]['duration_s'], abs=1e-6) == 12.0

        # Compatible compare check with an imported CSV matching same 2 sensors
        csv2 = b'entity_id,state,last_changed\ninput_select.csi_training_location,Studio,2026-12-23T14:00:00Z\nsensor.synth_01_movement_score,0.2,2026-12-23T14:00:01Z\nsensor.synth_02_movement_score,0.8,2026-12-23T14:00:02Z\ninput_select.csi_training_location,Not Training,2026-12-23T14:00:10Z\n'
        imp2 = client.post('/import', data={'name': 'CSV Match', 'consent': 'yes', 'token': CSRF}, files={'file': ('m.csv', csv2, 'text/csv')}, follow_redirects=False).headers['location']
        sid2 = int(imp2.rsplit('/', 1)[-1])
        cmp_data = client.get(f'/compare/data?ids={sid}&ids={sid2}').json()
        assert cmp_data['repeatability_diagnostics']['matching_sensors'] is True

        # Home page shows provenance badge
        assert 'HA recording' in client.get('/').text


def test_helper_interruption_and_network_drop_and_startup_reconciliation(tmp_path, monkeypatch):
    sensors = ['sensor.synth_01_movement_score']
    states = _make_sample_states(sensor_count=1, helper_count=1)
    client = TestClient(app)

    # 1. Location helper becomes unavailable mid-recording -> marks interrupted & preserves committed samples
    with MockHAServer(
        expected_token='int-tok',
        states_payload=states,
        initial_snapshot=_default_snapshot(sensors),
        subscription_events=[
            {'c': {sensors[0]: {'+': {'s': '0.40', 'lc': 1798028001.0}}}},
            {'c': {'input_select.csi_training_location': {'+': {'s': 'unavailable', 'lc': 1798028002.0}}}},
            {'c': {sensors[0]: {'+': {'s': '0.90', 'lc': 1798028003.0}}}},  # must NOT be accepted after helper unavailable
        ],
    ) as srv:
        _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='int-tok')
        assert client.post('/record/start', data={'name': 'Helper Drop', 'consent': 'yes', 'token': CSRF}, follow_redirects=False).status_code == 303
        for _ in range(40):
            st = client.get('/record/status').json()
            if st['status'] == STATE_INTERRUPTED:
                break
            time.sleep(0.05)
        assert st['status'] == STATE_INTERRUPTED
        assert st['stop_reason'] == 'helper_unavailable'
        assert st['sample_count'] == 1

        # Discard interrupted draft cleanly without touching config
        rid = st['recording_id']
        assert client.post(f'/record/{rid}/discard', data={'token': CSRF}).status_code == 400  # confirm required
        assert client.post(f'/record/{rid}/discard', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303
        assert client.get('/record/status').json()['status'] == STATE_DISCARDED

    # 2. Network drop mid-recording -> marks interrupted & preserves committed samples
    with MockHAServer(
        expected_token='int-tok',
        states_payload=states,
        initial_snapshot=_default_snapshot(sensors),
        subscription_mode='drop_after_events',
        subscription_events=[
            {'c': {sensors[0]: {'+': {'s': '0.35', 'lc': 1798028101.0}}}},
        ],
    ) as srv2:
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv2.port}')
        assert client.post('/connections/discover', data={'token': CSRF}, follow_redirects=False).status_code == 303
        assert client.post('/connections/config/save', data={'token': CSRF, 'sensors': sensors, 'label_entity': 'input_select.csi_training_location'}, follow_redirects=False).status_code == 303
        assert client.post('/record/start', data={'name': 'Net Drop', 'consent': 'yes', 'token': CSRF}, follow_redirects=False).status_code == 303
        for _ in range(40):
            st2 = client.get('/record/status').json()
            if st2['status'] == STATE_INTERRUPTED:
                break
            time.sleep(0.05)
        assert st2['status'] == STATE_INTERRUPTED
        assert st2['sample_count'] == 1
        assert client.post(f'/record/{st2["recording_id"]}/discard', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303

    # 3. Startup reconciliation marks stale 'recording' DB row interrupted without connecting
    with closing(db()) as conn, conn:
        conn.execute(
            'INSERT INTO ha_recordings(recording_uid, name, status, connection_identity, label_entity, sensor_entities_json, consent_confirmed, consent_confirmed_at, created_at, started_at, started_ts, sample_count) '
            'VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 1)',
            ('orphan-uid-1', 'Crashed Run', STATE_RECORDING, 'ws://127.0.0.1:1/api/websocket', 'input_select.csi_training_location', json.dumps(sensors), '2026-12-26 20:00:00 UTC', '2026-12-26 20:00:00 UTC', '2026-12-26 20:00:00 UTC', 1798027200.0),
        )
    st_after = client.get('/record/status').json()
    assert st_after['status'] == STATE_INTERRUPTED
    assert st_after['stop_reason'] == 'application_restart'


def test_duration_and_row_limits_and_shutdown(tmp_path, monkeypatch):
    sensors = ['sensor.synth_01_movement_score']
    token_file = _write_token_file(tmp_path, token='lim-tok')
    db_path = tmp_path / 'lim.sqlite3'
    monkeypatch.setenv('CSI_DB', str(db_path))

    def _local_db():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        from app import SCHEMA
        conn.executescript(SCHEMA)
        return conn

    with closing(_local_db()) as conn, conn:
        conn.execute(
            'INSERT INTO ha_sensor_config(id, schema_version, connection_identity, label_entity, sensor_entities_json, created_at, updated_at) VALUES(1, 1, ?, ?, ?, ?, ?)',
            ('temp', 'input_select.csi_training_location', json.dumps(sensors), 'now', 'now'),
        )

    # 1. Duration limit enforcement
    with MockHAServer(expected_token='lim-tok', initial_snapshot=_default_snapshot(sensors)) as srv:
        with closing(_local_db()) as conn, conn:
            conn.execute('UPDATE ha_sensor_config SET connection_identity = ? WHERE id = 1', (f'ws://127.0.0.1:{srv.port}/api/websocket',))
        mgr = RecordingManager(_local_db, persist_experiment, max_duration_seconds=0.25, max_rows=100, batch_size=2, flush_interval_seconds=0.05)
        try:
            mgr.start_recording(
                name='Dur Cap',
                consent='yes',
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
            )
            srv.push_event({'c': {sensors[0]: {'+': {'s': '0.2', 'lc': 1798029001.0}}}})
            for _ in range(40):
                st = mgr.get_status()
                if st['status'] == STATE_STOPPED:
                    break
                time.sleep(0.05)
            assert st['status'] == STATE_STOPPED
            assert st['stop_reason'] == 'duration_limit_reached'
            assert st['sample_count'] == 1
            assert srv.unsubscribed_count >= 1
            mgr.discard_recording(st['recording_id'], 'yes')
        finally:
            mgr.shutdown()

    # 2. Row limit enforcement + application shutdown
    with MockHAServer(expected_token='lim-tok', initial_snapshot=_default_snapshot(sensors)) as srv:
        with closing(_local_db()) as conn, conn:
            conn.execute('UPDATE ha_sensor_config SET connection_identity = ? WHERE id = 1', (f'ws://127.0.0.1:{srv.port}/api/websocket',))
        mgr2 = RecordingManager(_local_db, persist_experiment, max_duration_seconds=60.0, max_rows=3, batch_size=2, flush_interval_seconds=0.05)
        try:
            mgr2.start_recording(
                name='Row Cap',
                consent='yes',
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
            )
            for i in range(6):
                srv.push_event({'c': {sensors[0]: {'+': {'s': '0.3', 'lc': 1798029100.0 + i}}}})
            for _ in range(40):
                st2 = mgr2.get_status()
                if st2['status'] == STATE_STOPPED:
                    break
                time.sleep(0.05)
            assert st2['status'] == STATE_STOPPED
            assert st2['stop_reason'] == 'row_limit_reached'
            assert st2['sample_count'] == 3
            mgr2.discard_recording(st2['recording_id'], 'yes')

            # Start again and verify clean shutdown marks interrupted
            mgr2.start_recording(
                name='Shutdown Run',
                consent='yes',
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
            )
            srv.push_event({'c': {sensors[0]: {'+': {'s': '0.4', 'lc': 1798029200.0}}}})
            time.sleep(0.1)
            mgr2.shutdown()
            st3 = mgr2.get_status()
            assert st3['status'] == STATE_INTERRUPTED
            assert st3['stop_reason'] == 'application_shutdown'
            assert st3['sample_count'] == 1
        finally:
            mgr2.shutdown()


def test_empty_or_partial_stream_cannot_finalize_and_atomic_rollback(tmp_path, monkeypatch):
    sensors = ['sensor.synth_01_movement_score', 'sensor.synth_02_movement_score']
    states = _make_sample_states(sensor_count=2, helper_count=1)
    client = TestClient(app)

    # Record only sensor_01, leaving sensor_02 with 0 samples
    with MockHAServer(
        expected_token='partial-tok',
        states_payload=states,
        initial_snapshot=_default_snapshot(sensors),
        subscription_events=[
            {'c': {sensors[0]: {'+': {'s': '0.5', 'lc': 1798029500.0}}}},
        ],
    ) as srv:
        _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='partial-tok')
        assert client.post('/record/start', data={'name': 'Partial', 'consent': 'yes', 'token': CSRF}, follow_redirects=False).status_code == 303
        for _ in range(40):
            if client.get('/record/status').json()['sample_count'] == 1:
                break
            time.sleep(0.05)
        assert client.post('/record/stop', data={'token': CSRF}, follow_redirects=False).status_code == 303
        rid = client.get('/record/status').json()['recording_id']

        # Save must be rejected (400) and draft retained without fabricating samples
        r_save = client.post(f'/record/{rid}/save', data={'token': CSRF})
        assert r_save.status_code == 400
        assert 'Cannot finalize' in client.get('/record').text
        assert client.get('/record/status').json()['status'] == STATE_STOPPED
        assert client.post(f'/record/{rid}/discard', data={'token': CSRF, 'confirm': 'yes'}, follow_redirects=False).status_code == 303

    # Atomic persistence failure handling during save
    with MockHAServer(
        expected_token='partial-tok',
        states_payload=states,
        initial_snapshot=_default_snapshot(sensors),
        subscription_events=[
            {'c': {sensors[0]: {'+': {'s': '0.5', 'lc': 1798029600.0}}}},
            {'c': {sensors[1]: {'+': {'s': '0.6', 'lc': 1798029601.0}}}},
        ],
    ) as srv2:
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv2.port}')
        assert client.post('/connections/discover', data={'token': CSRF}, follow_redirects=False).status_code == 303
        assert client.post('/connections/config/save', data={'token': CSRF, 'sensors': sensors, 'label_entity': 'input_select.csi_training_location'}, follow_redirects=False).status_code == 303
        assert client.post('/record/start', data={'name': 'Atomic Fail', 'consent': 'yes', 'token': CSRF}, follow_redirects=False).status_code == 303
        for _ in range(40):
            if client.get('/record/status').json()['sample_count'] == 2:
                break
            time.sleep(0.05)
        assert client.post('/record/stop', data={'token': CSRF}, follow_redirects=False).status_code == 303
        rid2 = client.get('/record/status').json()['recording_id']

        from app import recording_manager
        def _boom(*args, **kwargs):
            raise sqlite3.OperationalError('Simulated disk error')
        monkeypatch.setattr(recording_manager, '_persist_experiment', _boom)
        with pytest.raises(sqlite3.OperationalError):
            recording_manager.save_recording(rid2)
        # Draft remains intact as stopped and sessions remains empty
        assert client.get('/record/status').json()['status'] == STATE_STOPPED
        with closing(db()) as conn:
            assert conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 0


def test_concurrent_start_prevention_and_csrf_and_tls_recording(tmp_path, monkeypatch):
    certs = _create_test_ca_and_certs(tmp_path / 'certs')
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=str(certs['srv_crt']), keyfile=str(certs['srv_key']))
    sensors = ['sensor.synth_01_movement_score']
    states = _make_sample_states(sensor_count=1, helper_count=1)

    with MockHAServer(
        expected_token='tls-rec-tok',
        ssl_context=server_ssl,
        states_payload=states,
        initial_snapshot=_default_snapshot(sensors),
        subscription_events=[
            {'c': {sensors[0]: {'+': {'s': '0.42', 'lc': 1798029700.0}}}},
        ],
    ) as srv:
        client = TestClient(app)
        _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='tls-rec-tok', ca_file=certs['ca_crt'])

        # CSRF enforced on all recording endpoints
        assert client.post('/record/start', data={'name': 'X', 'consent': 'yes', 'token': 'bad'}).status_code == 403
        assert client.post('/record/stop', data={'token': 'bad'}).status_code == 403
        assert client.post('/record/1/save', data={'token': 'bad'}).status_code == 403
        assert client.post('/record/1/discard', data={'token': 'bad', 'confirm': 'yes'}).status_code == 403

        # Concurrent start requests: only one succeeds (303), second fails (409)
        c2 = TestClient(app)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(client.post, '/record/start', data={'name': 'TLS Run', 'consent': 'yes', 'token': CSRF}, follow_redirects=False)
            f2 = pool.submit(c2.post, '/record/start', data={'name': 'TLS Run 2', 'consent': 'yes', 'token': CSRF}, follow_redirects=False)
            r1 = f1.result(timeout=5.0)
            r2 = f2.result(timeout=5.0)
        assert sorted([r1.status_code, r2.status_code]) == [303, 409]

        for _ in range(40):
            if client.get('/record/status').json()['sample_count'] == 1:
                break
            time.sleep(0.05)
        assert client.post('/record/stop', data={'token': CSRF}, follow_redirects=False).status_code == 303
        rid = client.get('/record/status').json()['recording_id']
        assert client.post(f'/record/{rid}/save', data={'token': CSRF}, follow_redirects=False).status_code == 303
        assert client.get('/record/status').json()['status'] == STATE_SAVED


def test_lifespan_shutdown_and_v02_db_backward_compatibility(tmp_path, monkeypatch):
    # 1. Create a v0.2-only SQLite database (no Phase 0.3B/0.3C tables yet)
    db_path = tmp_path / 'v02_compat.sqlite3'
    monkeypatch.setenv('CSI_DB', str(db_path))
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executescript('''
            CREATE TABLE sessions(id INTEGER PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, imported TEXT NOT NULL, label_entity TEXT NOT NULL, invalid INTEGER NOT NULL, ignored INTEGER NOT NULL);
            CREATE TABLE samples(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, entity TEXT NOT NULL, ts REAL NOT NULL, score REAL NOT NULL);
            CREATE TABLE labels(session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, ts REAL NOT NULL, room TEXT NOT NULL);
            CREATE TABLE sensor_aliases(entity TEXT PRIMARY KEY, alias TEXT NOT NULL, updated TEXT NOT NULL);
        ''')
        conn.execute("INSERT INTO sessions VALUES(1, 'Legacy v0.2 Exp', 'legacy-digest', '2026-12-26 12:00 UTC', 'input_select.csi_training_location', 0, 0)")
        conn.execute("INSERT INTO samples VALUES(1, 'sensor.synth_01_movement_score', 1798027201.0, 0.25)")
        conn.execute("INSERT INTO labels VALUES(1, 1798027200.0, 'Office')")
        conn.execute("INSERT INTO labels VALUES(1, 1798027210.0, 'Not Training')")

    sensors = ['sensor.synth_01_movement_score']
    states = _make_sample_states(sensor_count=1, helper_count=1)

    with MockHAServer(expected_token='life-tok', states_payload=states, initial_snapshot=_default_snapshot(sensors)) as srv:
        with TestClient(app) as client:
            # Existing v0.2 session remains readable
            assert client.get('/sessions/1').status_code == 200
            _seed_saved_config(client, monkeypatch, tmp_path, srv, sensors=sensors, token='life-tok')
            assert client.post('/record/start', data={'name': 'Lifespan Run', 'consent': 'yes', 'token': CSRF}, follow_redirects=False).status_code == 303
            srv.push_event({'c': {sensors[0]: {'+': {'s': '0.65', 'lc': 1798030000.0}}}})
            for _ in range(40):
                if client.get('/record/status').json()['sample_count'] == 1:
                    break
                time.sleep(0.05)
        # Exiting `with TestClient(app)` triggers FastAPI lifespan shutdown -> active recording cleanly interrupted
        with closing(sqlite3.connect(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rec_row = conn.execute('SELECT status, stop_reason, sample_count FROM ha_recordings ORDER BY id DESC LIMIT 1').fetchone()
            assert rec_row['status'] == STATE_INTERRUPTED
            assert rec_row['stop_reason'] == 'application_shutdown'
            assert rec_row['sample_count'] == 1
