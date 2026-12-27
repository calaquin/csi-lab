"""Explicit, consent-based Home Assistant experimental recording manager (Phase 0.3C)."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
import uuid
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable

from analysis import MAX_SENSORS, MIN_SENSORS
from home_assistant import (
    _HA_WS_LOGGER,
    HA_CLOSE_TIMEOUT_SECONDS,
    HA_CONNECT_TIMEOUT_SECONDS,
    HA_AUTH_TIMEOUT_SECONDS,
    HA_DISCOVERY_TIMEOUT_SECONDS,
    HA_MAX_LABEL_LENGTH,
    HA_MAX_MESSAGE_BYTES,
    HA_RECORDING_PING_INTERVAL_SECONDS,
    HA_RECORDING_PING_TIMEOUT_SECONDS,
    HA_SUBSCRIPTION_MAX_MESSAGE_BYTES,
    ENV_HA_CA_FILE,
    ENV_HA_TOKEN_FILE,
    HAConfigError,
    HAPreflightError,
    _NoRedirectConnect,
    _authenticate_ws,
    _map_ws_exception,
    _sanitize_display_text,
    build_ha_ssl_context,
    inspect_ha_config,
    is_movement_score_entity,
    is_training_location_entity,
    open_ha_subscription,
    parse_ha_timestamp,
    parse_movement_score_state,
    read_ha_token,
    unsubscribe_and_close,
    validate_subscription_preflight,
)

MAX_RECORDING_DURATION_SECONDS = 30 * 60
MAX_RECORDING_ROWS = 100_000
RECORDING_BATCH_SIZE = 25
RECORDING_FLUSH_INTERVAL_SECONDS = 0.5
RECORDING_PREFLIGHT_WAIT_SECONDS = 15.0
RECORDING_STOP_WAIT_SECONDS = 5.0
MAX_EXPERIMENT_NAME_LENGTH = 100

STATE_IDLE = 'idle'
STATE_STARTING = 'starting'
STATE_RECORDING = 'recording'
STATE_STOPPING = 'stopping'
STATE_STOPPED = 'stopped'
STATE_INTERRUPTED = 'interrupted'
STATE_SAVED = 'saved'
STATE_DISCARDED = 'discarded'

ACTIVE_RECORDING_STATES = frozenset({STATE_STARTING, STATE_RECORDING, STATE_STOPPING})
PENDING_DRAFT_STATES = frozenset({STATE_STOPPED, STATE_INTERRUPTED})
BLOCKING_RECORDING_STATES = ACTIVE_RECORDING_STATES | PENDING_DRAFT_STATES

RECORDING_SCHEMA = '''
CREATE TABLE IF NOT EXISTS ha_recordings(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_uid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    connection_identity TEXT NOT NULL,
    label_entity TEXT NOT NULL,
    sensor_entities_json TEXT NOT NULL,
    consent_confirmed INTEGER NOT NULL,
    consent_confirmed_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    stopped_at TEXT,
    started_ts REAL,
    stopped_ts REAL,
    stop_reason TEXT,
    error_message TEXT,
    invalid_events INTEGER NOT NULL DEFAULT 0,
    unavailable_events INTEGER NOT NULL DEFAULT 0,
    duplicate_events INTEGER NOT NULL DEFAULT 0,
    out_of_order_events INTEGER NOT NULL DEFAULT 0,
    ignored_events INTEGER NOT NULL DEFAULT 0,
    sample_count INTEGER NOT NULL DEFAULT 0,
    label_count INTEGER NOT NULL DEFAULT 0,
    finalized_session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS ha_recording_samples(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES ha_recordings(id) ON DELETE CASCADE,
    entity TEXT NOT NULL,
    ts REAL NOT NULL,
    score REAL NOT NULL,
    received_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ha_rec_samples_lookup ON ha_recording_samples(recording_id, entity, ts);
CREATE TABLE IF NOT EXISTS ha_recording_labels(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES ha_recordings(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    room TEXT NOT NULL,
    received_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ha_rec_labels_lookup ON ha_recording_labels(recording_id, ts);
CREATE TABLE IF NOT EXISTS session_metadata(
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    recording_uid TEXT,
    connection_identity TEXT,
    started_at TEXT,
    stopped_at TEXT,
    stop_reason TEXT,
    consent_confirmed_at TEXT,
    invalid_events INTEGER NOT NULL DEFAULT 0,
    unavailable_events INTEGER NOT NULL DEFAULT 0,
    duplicate_events INTEGER NOT NULL DEFAULT 0,
    out_of_order_events INTEGER NOT NULL DEFAULT 0,
    ignored_events INTEGER NOT NULL DEFAULT 0
);
'''


class RecordingError(Exception):
    """Sanitized recording lifecycle error carrying an HTTP status code."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def _fmt_utc_ts(ts: float | None) -> str | None:
    if ts is None:
        return None
    dt = datetime.fromtimestamp(ts, timezone.utc)
    if dt.microsecond:
        return dt.strftime('%Y-%m-%d %H:%M:%S.%f').rstrip('0').rstrip('.') + ' UTC'
    return dt.strftime('%Y-%m-%d %H:%M:%S UTC')


def _stop_reason_category(status: str, reason: str | None) -> tuple[str, str]:
    if reason == 'manual_stop':
        return 'normal', 'Normally stopped'
    if reason in {'duration_limit_reached', 'row_limit_reached'}:
        return 'limit', 'Stopped by resource limit'
    if reason == 'connection_lost':
        return 'network', 'Interrupted by network loss'
    if reason == 'application_restart':
        return 'restart', 'Interrupted by application restart'
    if reason in {'helper_unavailable', 'helper_invalid'}:
        return 'helper', 'Interrupted by invalid or unavailable location helper'
    if reason in {'database_error', 'protocol_error', 'application_shutdown'}:
        return 'error', 'Interrupted by persistence, protocol, or shutdown event'
    if status == STATE_INTERRUPTED:
        return 'error', 'Interrupted recording'
    return 'normal', 'Normally stopped'


def _stop_reason_description(reason: str | None) -> str:
    mapping = {
        'manual_stop': 'Stopped manually by operator.',
        'duration_limit_reached': 'Stopped automatically after reaching the 30-minute maximum recording duration.',
        'row_limit_reached': 'Stopped automatically after reaching the 100,000-row combined measurement and label limit.',
        'helper_unavailable': 'Interrupted because the selected training-location helper became unavailable, unknown, or removed.',
        'helper_invalid': 'Interrupted because the selected training-location helper sent an invalid or untimestamped state.',
        'connection_lost': 'Interrupted because the Home Assistant WebSocket connection closed unexpectedly.',
        'protocol_error': 'Interrupted due to an unexpected Home Assistant WebSocket protocol message.',
        'database_error': 'Interrupted due to a local SQLite persistence error.',
        'application_shutdown': 'Interrupted because CSI Lab shut down while recording was active.',
        'application_restart': 'Interrupted because CSI Lab restarted before collection stopped cleanly.',
    }
    return mapping.get(reason or '', 'Recording stopped.')


class RecordingManager:
    """Thread-safe lifecycle manager and durable worker for explicit Home Assistant recordings."""

    def __init__(
        self,
        db_factory: Callable[[], sqlite3.Connection],
        persist_experiment_fn: Callable[..., int],
        *,
        operation_guard: threading.Lock | None = None,
        max_duration_seconds: float = MAX_RECORDING_DURATION_SECONDS,
        max_rows: int = MAX_RECORDING_ROWS,
        batch_size: int = RECORDING_BATCH_SIZE,
        flush_interval_seconds: float = RECORDING_FLUSH_INTERVAL_SECONDS,
        preflight_wait_seconds: float = RECORDING_PREFLIGHT_WAIT_SECONDS,
        stop_wait_seconds: float = RECORDING_STOP_WAIT_SECONDS,
        connect_timeout: float = HA_CONNECT_TIMEOUT_SECONDS,
        auth_timeout: float = HA_AUTH_TIMEOUT_SECONDS,
        subscription_timeout: float = HA_DISCOVERY_TIMEOUT_SECONDS,
        close_timeout: float = HA_CLOSE_TIMEOUT_SECONDS,
        ping_interval: float | None = HA_RECORDING_PING_INTERVAL_SECONDS,
        ping_timeout: float | None = HA_RECORDING_PING_TIMEOUT_SECONDS,
        subscription_max_bytes: int = HA_SUBSCRIPTION_MAX_MESSAGE_BYTES,
    ):
        self._db_factory = db_factory
        self._persist_experiment = persist_experiment_fn
        self._operation_guard = operation_guard
        self.max_duration_seconds = float(max_duration_seconds)
        self.max_rows = int(max_rows)
        self.batch_size = int(batch_size)
        self.flush_interval_seconds = float(flush_interval_seconds)
        self.preflight_wait_seconds = float(preflight_wait_seconds)
        self.stop_wait_seconds = float(stop_wait_seconds)
        self.connect_timeout = float(connect_timeout)
        self.auth_timeout = float(auth_timeout)
        self.subscription_timeout = float(subscription_timeout)
        self.close_timeout = float(close_timeout)
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.subscription_max_bytes = int(subscription_max_bytes)

        self._lock = threading.Lock()
        self._active: dict[str, Any] | None = None
        self._worker_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._ready_event: threading.Event | None = None
        self._stopped_event: threading.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._async_stop_event: asyncio.Event | None = None
        self._preflight_error: str | None = None
        self._requested_stop_reason: str | None = None
        self._last_outcome: dict[str, Any] | None = None
        self._ambiguous_drafts: list[dict[str, Any]] = []

    def is_active_operation(self) -> bool:
        """Return True while a recording worker is starting, recording, or stopping."""
        with self._lock:
            return self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES

    def get_ambiguous_drafts(self) -> list[dict[str, Any]]:
        """Return any saved recording drafts whose redundant rows could not be safely reconciled."""
        with self._lock:
            return [dict(item) for item in self._ambiguous_drafts]

    def clear_saved_outcome_for_session(self, session_id: int) -> None:
        """Clear cached saved-outcome banner if its finalized experiment was deleted."""
        with self._lock:
            if self._last_outcome is not None and self._last_outcome.get('finalized_session_id') == session_id:
                self._last_outcome = None

    def reset_in_memory_state(self) -> None:
        """Clear process-local state after ensuring any active worker is stopped (for tests)."""
        self.shutdown()
        with self._lock:
            self._active = None
            self._last_outcome = None
            self._ambiguous_drafts = []
            self._preflight_error = None
            self._requested_stop_reason = None

    def _reconcile_saved_drafts_conn(self, conn: sqlite3.Connection) -> tuple[int, list[dict[str, Any]]]:
        """Verify and remove redundant draft rows for previously finalized Phase 0.3C recordings.

        Never removes rows for ambiguous or inconsistent records; reports them for operator review.
        """
        candidates = conn.execute(
            'SELECT * FROM ha_recordings '
            'WHERE (status = ? OR finalized_session_id IS NOT NULL) '
            'AND (EXISTS (SELECT 1 FROM ha_recording_samples s WHERE s.recording_id = ha_recordings.id) '
            '  OR EXISTS (SELECT 1 FROM ha_recording_labels l WHERE l.recording_id = ha_recordings.id))',
            (STATE_SAVED,),
        ).fetchall()

        cleaned = 0
        ambiguous: list[dict[str, Any]] = []
        for rec in candidates:
            rid = rec['id']
            sid = rec['finalized_session_id']
            reason: str | None = None
            if rec['status'] != STATE_SAVED:
                reason = f'Draft has status "{rec["status"]}" alongside finalized_session_id={sid}.'
            elif sid is None:
                reason = 'Saved recording has no finalized_session_id reference.'
            else:
                sess = conn.execute('SELECT id, digest, label_entity FROM sessions WHERE id = ?', (sid,)).fetchone()
                expected_digest = f'ha-recording:{rec["recording_uid"]}'
                if not sess:
                    reason = f'Referenced finalized experiment #{sid} no longer exists.'
                elif sess['digest'] != expected_digest or sess['label_entity'] != rec['label_entity']:
                    reason = f'Referenced experiment #{sid} metadata does not match draft {rec["recording_uid"]}.'
                else:
                    draft_samples = dict(
                        conn.execute(
                            'SELECT entity, COUNT(*) FROM ha_recording_samples WHERE recording_id = ? GROUP BY entity',
                            (rid,),
                        ).fetchall()
                    )
                    fin_samples = dict(
                        conn.execute(
                            'SELECT entity, COUNT(*) FROM samples WHERE session_id = ? GROUP BY entity',
                            (sid,),
                        ).fetchall()
                    )
                    draft_labels = conn.execute(
                        'SELECT COUNT(*) FROM ha_recording_labels WHERE recording_id = ?',
                        (rid,),
                    ).fetchone()[0]
                    fin_labels = conn.execute(
                        'SELECT COUNT(*) FROM labels WHERE session_id = ?',
                        (sid,),
                    ).fetchone()[0]
                    if not fin_samples or draft_samples != fin_samples or draft_labels != fin_labels:
                        reason = f'Draft measurement/label counts do not match finalized experiment #{sid}.'

            if reason is None:
                conn.execute('DELETE FROM ha_recording_samples WHERE recording_id = ?', (rid,))
                conn.execute('DELETE FROM ha_recording_labels WHERE recording_id = ?', (rid,))
                cleaned += 1
            else:
                ambiguous.append({
                    'recording_id': rid,
                    'name': rec['name'],
                    'status': rec['status'],
                    'finalized_session_id': sid,
                    'reason': reason,
                })
        return cleaned, ambiguous

    def reconcile_saved_drafts(self) -> tuple[int, list[dict[str, Any]]]:
        """Run redundant-row reconciliation for saved recordings in an atomic transaction."""
        with self._lock:
            with closing(self._db_factory()) as conn, conn:
                cleaned, ambiguous = self._reconcile_saved_drafts_conn(conn)
            self._ambiguous_drafts = ambiguous
            return cleaned, list(ambiguous)

    def reconcile_startup(self) -> int:
        """Mark unfinished in-flight drafts interrupted and reconcile verified redundant saved rows."""
        now_str = _utc_now_str()
        now_ts = time.time()
        with self._lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return 0
            with closing(self._db_factory()) as conn, conn:
                cur = conn.execute(
                    'UPDATE ha_recordings '
                    'SET status = ?, stopped_at = COALESCE(stopped_at, ?), '
                    'stopped_ts = COALESCE(stopped_ts, ?), '
                    'stop_reason = COALESCE(stop_reason, ?), '
                    'error_message = COALESCE(error_message, ?) '
                    'WHERE status IN (?, ?, ?)',
                    (
                        STATE_INTERRUPTED,
                        now_str,
                        now_ts,
                        'application_restart',
                        'Recording was interrupted because CSI Lab restarted before collection stopped cleanly. '
                        'Committed events up to the last transaction batch were preserved.',
                        STATE_STARTING,
                        STATE_RECORDING,
                        STATE_STOPPING,
                    ),
                )
                _, ambiguous = self._reconcile_saved_drafts_conn(conn)
                self._ambiguous_drafts = ambiguous
                return cur.rowcount

    def _reconcile_orphaned_active_rows_locked(self, conn: sqlite3.Connection) -> None:
        """If no live worker thread exists, reconcile stale active rows and verify saved drafts."""
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        now_str = _utc_now_str()
        now_ts = time.time()
        conn.execute(
            'UPDATE ha_recordings '
            'SET status = ?, stopped_at = COALESCE(stopped_at, ?), '
            'stopped_ts = COALESCE(stopped_ts, ?), '
            'stop_reason = COALESCE(stop_reason, ?), '
            'error_message = COALESCE(error_message, ?) '
            'WHERE status IN (?, ?, ?)',
            (
                STATE_INTERRUPTED,
                now_str,
                now_ts,
                'application_restart',
                'Recording was interrupted because CSI Lab restarted before collection stopped cleanly. '
                'Committed events up to the last transaction batch were preserved.',
                STATE_STARTING,
                STATE_RECORDING,
                STATE_STOPPING,
            ),
        )
        _, ambiguous = self._reconcile_saved_drafts_conn(conn)
        self._ambiguous_drafts = ambiguous

    def get_status(self) -> dict[str, Any]:
        """Return sanitized recording status from memory or SQLite with zero HA network activity."""
        with self._lock:
            if self._active is not None:
                st = dict(self._active)
                st['per_sensor_counts'] = dict(self._active['per_sensor_counts'])
                st['per_sensor_status'] = dict(self._active['per_sensor_status'])
                st['sensors'] = list(self._active['sensors'])
                if st['status'] == STATE_RECORDING and st.get('mono_start') is not None:
                    st['elapsed_s'] = round(max(0.0, time.monotonic() - st['mono_start']), 1)
                elif st.get('started_ts') is not None and st.get('stopped_ts') is not None:
                    st['elapsed_s'] = round(max(0.0, st['stopped_ts'] - st['started_ts']), 1)
                else:
                    st['elapsed_s'] = 0.0
                st.pop('mono_start', None)
                if st['status'] in PENDING_DRAFT_STATES:
                    missing = [e for e in st['sensors'] if st['per_sensor_counts'].get(e, 0) == 0]
                    cat_code, cat_label = _stop_reason_category(st['status'], st.get('stop_reason'))
                    st['missing_sensors'] = missing
                    st['finalizable'] = bool(st['sample_count'] > 0 and not missing)
                    st['stop_category'] = cat_code
                    st['stop_category_label'] = cat_label
                    st['duration_uncertain'] = st.get('stop_reason') == 'application_restart'
                    st['last_committed_ts'] = st.get('last_committed_ts')
                    st['last_committed_at'] = _fmt_utc_ts(st.get('last_committed_ts'))
                return st

            with closing(self._db_factory()) as conn, conn:
                self._reconcile_orphaned_active_rows_locked(conn)
                row = conn.execute(
                    'SELECT * FROM ha_recordings WHERE status IN (?, ?) ORDER BY id DESC LIMIT 1',
                    (STATE_STOPPED, STATE_INTERRUPTED),
                ).fetchone()
                if row:
                    return self._row_to_status(conn, row)

            if self._last_outcome is not None:
                return dict(self._last_outcome)

        return {
            'recording_id': None,
            'recording_uid': None,
            'name': None,
            'status': STATE_IDLE,
            'sensors': [],
            'label_entity': None,
            'connection_identity': None,
            'started_at': None,
            'stopped_at': None,
            'elapsed_s': 0.0,
            'max_duration_s': self.max_duration_seconds,
            'max_rows': self.max_rows,
            'sample_count': 0,
            'label_count': 0,
            'current_label': None,
            'per_sensor_counts': {},
            'per_sensor_status': {},
            'invalid_events': 0,
            'unavailable_events': 0,
            'duplicate_events': 0,
            'out_of_order_events': 0,
            'ignored_events': 0,
            'stop_reason': None,
            'stop_reason_text': None,
            'stop_category': None,
            'stop_category_label': None,
            'duration_uncertain': False,
            'last_committed_ts': None,
            'last_committed_at': None,
            'missing_sensors': [],
            'finalizable': False,
            'error_message': None,
            'finalized_session_id': None,
        }

    def _row_to_status(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        sensors = json.loads(row['sensor_entities_json'])
        counts = {e: 0 for e in sensors}
        for cr in conn.execute(
            'SELECT entity, COUNT(*) AS cnt FROM ha_recording_samples WHERE recording_id = ? GROUP BY entity',
            (row['id'],),
        ):
            if cr['entity'] in counts:
                counts[cr['entity']] = cr['cnt']
        sample_total = sum(counts.values())

        last_label_row = conn.execute(
            'SELECT room FROM ha_recording_labels WHERE recording_id = ? ORDER BY id DESC LIMIT 1',
            (row['id'],),
        ).fetchone()
        current_label = last_label_row['room'] if last_label_row else None

        max_sample_ts = conn.execute(
            'SELECT MAX(ts) FROM ha_recording_samples WHERE recording_id = ?',
            (row['id'],),
        ).fetchone()[0]
        max_label_ts = conn.execute(
            'SELECT MAX(ts) FROM ha_recording_labels WHERE recording_id = ?',
            (row['id'],),
        ).fetchone()[0]
        ts_candidates = [float(t) for t in (max_sample_ts, max_label_ts) if t is not None]
        last_committed_ts = max(ts_candidates) if ts_candidates else None

        elapsed = 0.0
        if row['started_ts'] is not None and row['stopped_ts'] is not None:
            elapsed = round(max(0.0, row['stopped_ts'] - row['started_ts']), 1)

        missing_sensors = [e for e in sensors if counts.get(e, 0) == 0]
        cat_code, cat_label = _stop_reason_category(row['status'], row['stop_reason'])

        return {
            'recording_id': row['id'],
            'recording_uid': row['recording_uid'],
            'name': row['name'],
            'status': row['status'],
            'sensors': sensors,
            'label_entity': row['label_entity'],
            'connection_identity': row['connection_identity'],
            'consent_confirmed_at': row['consent_confirmed_at'],
            'started_at': row['started_at'],
            'stopped_at': row['stopped_at'],
            'last_committed_ts': last_committed_ts,
            'last_committed_at': _fmt_utc_ts(last_committed_ts),
            'elapsed_s': elapsed,
            'duration_uncertain': row['stop_reason'] == 'application_restart',
            'max_duration_s': self.max_duration_seconds,
            'max_rows': self.max_rows,
            'sample_count': sample_total,
            'label_count': row['label_count'],
            'current_label': current_label,
            'per_sensor_counts': counts,
            'per_sensor_status': {e: 'stopped' for e in sensors},
            'missing_sensors': missing_sensors,
            'finalizable': bool(sample_total > 0 and not missing_sensors),
            'invalid_events': row['invalid_events'],
            'unavailable_events': row['unavailable_events'],
            'duplicate_events': row['duplicate_events'],
            'out_of_order_events': row['out_of_order_events'],
            'ignored_events': row['ignored_events'],
            'stop_reason': row['stop_reason'],
            'stop_reason_text': _stop_reason_description(row['stop_reason']),
            'stop_category': cat_code,
            'stop_category_label': cat_label,
            'error_message': row['error_message'],
            'finalized_session_id': row['finalized_session_id'],
        }

    def start_recording(
        self,
        *,
        name: str,
        consent: str,
        url: str | None = None,
        token_file: str | None = None,
        ca_file: str | None = None,
        allow_insecure_loopback: bool | None = None,
        allow_insecure_lan: bool | None = None,
    ) -> dict[str, Any]:
        """Validate preflight, freeze saved sensor config, connect, and start explicit recording."""
        clean_name = (name or '').strip()
        if not clean_name or len(clean_name) > MAX_EXPERIMENT_NAME_LENGTH:
            raise RecordingError(
                f'Experiment name is required and must be at most {MAX_EXPERIMENT_NAME_LENGTH} characters.',
                400,
            )
        if consent != 'yes':
            raise RecordingError(
                'Explicit consent confirmation is required before starting a recording. '
                'Confirm that all participants have consented.',
                400,
            )

        # Acquire shared HA operation guard while checking/launching so test/discovery cannot race start.
        acquired_op_guard = False
        if self._operation_guard is not None:
            acquired_op_guard = self._operation_guard.acquire(blocking=False)
            if not acquired_op_guard:
                raise RecordingError(
                    'Another Home Assistant connection test or discovery operation is currently running. '
                    'Wait for it to finish and try again.',
                    409,
                )

        try:
            with self._lock:
                if self._active is not None:
                    raise RecordingError(
                        f'Cannot start a new recording while an existing recording is "{self._active["status"]}".',
                        409,
                    )

                with closing(self._db_factory()) as conn, conn:
                    self._reconcile_orphaned_active_rows_locked(conn)
                    pending = conn.execute(
                        'SELECT id, status FROM ha_recordings WHERE status IN (?, ?, ?, ?, ?) LIMIT 1',
                        (
                            STATE_STARTING,
                            STATE_RECORDING,
                            STATE_STOPPING,
                            STATE_STOPPED,
                            STATE_INTERRUPTED,
                        ),
                    ).fetchone()
                    if pending:
                        raise RecordingError(
                            f'A recording draft (#{pending["id"]}, status "{pending["status"]}") is awaiting '
                            'save or discard. Save or discard it before starting a new recording.',
                            409,
                        )
                    cfg_row = conn.execute('SELECT * FROM ha_sensor_config WHERE id = 1').fetchone()
                    if not cfg_row:
                        raise RecordingError(
                            'No saved Home Assistant sensor configuration found. '
                            'Visit Connections to discover and save sensors and a training-location helper first.',
                            400,
                        )
                    try:
                        saved_sensors = json.loads(cfg_row['sensor_entities_json'])
                    except (ValueError, TypeError) as exc:
                        raise RecordingError('Saved Home Assistant sensor configuration is corrupted.', 400) from exc

                    if (
                        not isinstance(saved_sensors, list)
                        or len(saved_sensors) < MIN_SENSORS
                        or len(saved_sensors) > MAX_SENSORS
                        or len(saved_sensors) != len(set(saved_sensors))
                        or not all(is_movement_score_entity(e) for e in saved_sensors)
                    ):
                        raise RecordingError(
                            f'Saved sensor selection must contain between {MIN_SENSORS} and {MAX_SENSORS} '
                            'unique eligible movement-score sensors.',
                            400,
                        )

                    label_entity = cfg_row['label_entity']
                    if not is_training_location_entity(label_entity):
                        raise RecordingError(
                            'Saved training-location helper is invalid. Re-select a valid helper on Connections.',
                            400,
                        )
                    saved_identity = cfg_row['connection_identity']

                ha_cfg = inspect_ha_config(
                    url=url,
                    token_file=token_file,
                    ca_file=ca_file,
                    allow_insecure_loopback=allow_insecure_loopback,
                    allow_insecure_lan=allow_insecure_lan,
                )
                if not ha_cfg['configured'] or not ha_cfg['ws_endpoint']:
                    raise RecordingError(
                        ha_cfg['error_message'] or 'Home Assistant connection is not configured.',
                        400,
                    )
                if ha_cfg['ws_endpoint'] != saved_identity:
                    raise RecordingError(
                        f'Saved sensor configuration belongs to endpoint "{saved_identity}", which does not match '
                        f'the currently configured endpoint "{ha_cfg["ws_endpoint"]}". '
                        'Re-discover and save sensor configuration on Connections first.',
                        400,
                    )

                raw_token_file = (
                    token_file if token_file is not None else os.getenv(ENV_HA_TOKEN_FILE, '')
                ).strip()
                raw_ca_file = (
                    ca_file if ca_file is not None else os.getenv(ENV_HA_CA_FILE, '')
                ).strip()
                try:
                    token = read_ha_token(raw_token_file)
                    ssl_ctx = build_ha_ssl_context(ha_cfg['ws_endpoint'], raw_ca_file)
                except HAConfigError as exc:
                    raise RecordingError(exc.message, 400) from exc

                frozen_sensors = sorted(saved_sensors)
                now_str = _utc_now_str()
                rec_uid = uuid.uuid4().hex
                with closing(self._db_factory()) as conn, conn:
                    cur = conn.execute(
                        'INSERT INTO ha_recordings('
                        'recording_uid, name, status, connection_identity, label_entity, sensor_entities_json, '
                        'consent_confirmed, consent_confirmed_at, created_at'
                        ') VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?)',
                        (
                            rec_uid,
                            clean_name,
                            STATE_STARTING,
                            ha_cfg['ws_endpoint'],
                            label_entity,
                            json.dumps(frozen_sensors),
                            now_str,
                            now_str,
                        ),
                    )
                    rec_id = cur.lastrowid

                self._last_outcome = None
                self._preflight_error = None
                self._requested_stop_reason = None
                self._stop_event = threading.Event()
                self._ready_event = threading.Event()
                self._stopped_event = threading.Event()
                self._active = {
                    'recording_id': rec_id,
                    'recording_uid': rec_uid,
                    'name': clean_name,
                    'status': STATE_STARTING,
                    'sensors': frozen_sensors,
                    'label_entity': label_entity,
                    'connection_identity': ha_cfg['ws_endpoint'],
                    'consent_confirmed_at': now_str,
                    'started_at': None,
                    'stopped_at': None,
                    'started_ts': None,
                    'stopped_ts': None,
                    'mono_start': None,
                    'max_duration_s': self.max_duration_seconds,
                    'max_rows': self.max_rows,
                    'sample_count': 0,
                    'label_count': 0,
                    'current_label': None,
                    'per_sensor_counts': {e: 0 for e in frozen_sensors},
                    'per_sensor_status': {e: 'pending' for e in frozen_sensors},
                    'invalid_events': 0,
                    'unavailable_events': 0,
                    'duplicate_events': 0,
                    'out_of_order_events': 0,
                    'ignored_events': 0,
                    'stop_reason': None,
                    'stop_reason_text': None,
                    'stop_category': None,
                    'stop_category_label': None,
                    'duration_uncertain': False,
                    'last_committed_ts': None,
                    'last_committed_at': None,
                    'error_message': None,
                    'finalized_session_id': None,
                }
                self._worker_thread = threading.Thread(
                    target=self._worker_main,
                    args=(rec_id, ha_cfg, token, ssl_ctx, frozen_sensors, label_entity),
                    daemon=True,
                )
                self._worker_thread.start()
        finally:
            if acquired_op_guard and self._operation_guard is not None:
                self._operation_guard.release()

        # Wait outside _lock for subscription & initial-snapshot preflight to complete.
        ready_ev = self._ready_event
        if not ready_ev.wait(timeout=self.preflight_wait_seconds):
            self._trigger_stop('preflight_timeout')
            worker = self._worker_thread
            if worker is not None:
                worker.join(timeout=self.stop_wait_seconds)
            self._cleanup_failed_preflight(rec_id)
            raise RecordingError('Timed out during Home Assistant recording preflight.', 504)

        with self._lock:
            preflight_err = self._preflight_error
            if preflight_err is not None:
                worker = self._worker_thread
            else:
                worker = None
        if preflight_err is not None:
            if worker is not None:
                worker.join(timeout=self.stop_wait_seconds)
            self._cleanup_failed_preflight(rec_id)
            raise RecordingError(preflight_err, 400)

        return self.get_status()

    def _cleanup_failed_preflight(self, rec_id: int) -> None:
        with self._lock:
            with closing(self._db_factory()) as conn, conn:
                conn.execute('DELETE FROM ha_recordings WHERE id = ? AND status = ?', (rec_id, STATE_STARTING))
            self._active = None
            self._worker_thread = None
            self._stop_event = None
            self._ready_event = None
            self._stopped_event = None
            self._preflight_error = None

    def _trigger_stop(self, reason: str) -> None:
        with self._lock:
            if self._requested_stop_reason is None:
                self._requested_stop_reason = reason
            if self._stop_event is not None:
                self._stop_event.set()
            loop = self._loop
            async_ev = self._async_stop_event
            if loop is not None and async_ev is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(async_ev.set)
                except RuntimeError:
                    pass

    def stop_recording(self, reason: str = 'manual_stop') -> dict[str, Any]:
        """Request stop for the active recording and wait boundedly for clean socket closure."""
        with self._lock:
            need_stop = self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES
            stopped_ev = self._stopped_event if need_stop else None
            worker = self._worker_thread if need_stop else None

        if need_stop:
            self._trigger_stop(reason)
            if stopped_ev is not None:
                stopped_ev.wait(timeout=self.stop_wait_seconds)
            if worker is not None:
                worker.join(timeout=self.stop_wait_seconds)
        return self.get_status()

    def shutdown(self) -> None:
        """Stop any running worker cleanly during application shutdown without hanging indefinitely."""
        with self._lock:
            active_now = self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES
            stopped_ev = self._stopped_event
            worker = self._worker_thread
        if active_now:
            self._trigger_stop('application_shutdown')
            if stopped_ev is not None:
                stopped_ev.wait(timeout=self.stop_wait_seconds)
            if worker is not None:
                worker.join(timeout=self.stop_wait_seconds)

    def save_recording(self, recording_id: int) -> int:
        """Validate and atomically finalize a stopped/interrupted draft into the experiment library.

        Deletes redundant draft measurement and label rows inside the same atomic transaction
        after finalized persistence succeeds, leaving only minimal lifecycle metadata.
        """
        with self._lock:
            if self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES:
                raise RecordingError('Stop the active recording before saving it as an experiment.', 409)
            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=self.stop_wait_seconds)
                if self._worker_thread.is_alive():
                    raise RecordingError('Recording worker is still finishing shutdown; retry shortly.', 409)
                self._worker_thread = None

            with closing(self._db_factory()) as conn, conn:
                self._reconcile_orphaned_active_rows_locked(conn)
                rec = conn.execute('SELECT * FROM ha_recordings WHERE id = ?', (recording_id,)).fetchone()
                if not rec:
                    raise RecordingError('Recording draft not found.', 404)
                if rec['status'] == STATE_SAVED or rec['finalized_session_id'] is not None:
                    raise RecordingError('This recording has already been saved as an experiment.', 409)
                if rec['status'] not in PENDING_DRAFT_STATES:
                    raise RecordingError(f'Recording in status "{rec["status"]}" cannot be saved.', 400)

                frozen_sensors = sorted(json.loads(rec['sensor_entities_json']))
                sample_rows = conn.execute(
                    'SELECT entity, ts, score FROM ha_recording_samples WHERE recording_id = ? ORDER BY ts, id',
                    (recording_id,),
                ).fetchall()
                label_rows = conn.execute(
                    'SELECT ts, room FROM ha_recording_labels WHERE recording_id = ? ORDER BY ts, id',
                    (recording_id,),
                ).fetchall()

                if not sample_rows:
                    raise RecordingError(
                        'Cannot finalize an empty recording with zero recorded movement-score measurements. '
                        'Draft retained; discard it if no longer needed.',
                        400,
                    )

                grouped_samples: dict[str, list[tuple[float, float]]] = {e: [] for e in frozen_sensors}
                for r in sample_rows:
                    if r['entity'] in grouped_samples:
                        grouped_samples[r['entity']].append((float(r['ts']), float(r['score'])))

                empty_sensors = [e for e in frozen_sensors if not grouped_samples[e]]
                if empty_sensors:
                    raise RecordingError(
                        'Cannot finalize recording because the following selected sensor(s) recorded zero '
                        'measurements (CSI Lab refuses to fabricate placeholder samples or drop selected sensor '
                        f'identities): {", ".join(empty_sensors)}. Draft retained.',
                        400,
                    )

                labels_list = [(float(r['ts']), str(r['room'])) for r in label_rows]
                digest = f'ha-recording:{rec["recording_uid"]}'
                metadata = {
                    'source': 'home_assistant_recording',
                    'recording_uid': rec['recording_uid'],
                    'connection_identity': rec['connection_identity'],
                    'started_at': rec['started_at'],
                    'stopped_at': rec['stopped_at'],
                    'stop_reason': rec['stop_reason'],
                    'consent_confirmed_at': rec['consent_confirmed_at'],
                    'invalid_events': rec['invalid_events'],
                    'unavailable_events': rec['unavailable_events'],
                    'duplicate_events': rec['duplicate_events'],
                    'out_of_order_events': rec['out_of_order_events'],
                    'ignored_events': rec['ignored_events'],
                }

                sid = self._persist_experiment(
                    conn,
                    name=rec['name'],
                    digest=digest,
                    imported=rec['stopped_at'] or _utc_now_str(),
                    label_entity=rec['label_entity'],
                    ordered_samples=grouped_samples,
                    labels=labels_list,
                    invalid=rec['invalid_events'],
                    ignored=rec['ignored_events'],
                    metadata=metadata,
                )
                upd = conn.execute(
                    'UPDATE ha_recordings SET status = ?, finalized_session_id = ? '
                    'WHERE id = ? AND status IN (?, ?) AND finalized_session_id IS NULL',
                    (STATE_SAVED, sid, recording_id, STATE_STOPPED, STATE_INTERRUPTED),
                )
                if upd.rowcount != 1:
                    raise RecordingError('Recording draft state changed concurrently during save.', 409)

                # Remove redundant draft measurement and label rows atomically once finalization succeeds.
                conn.execute('DELETE FROM ha_recording_samples WHERE recording_id = ?', (recording_id,))
                conn.execute('DELETE FROM ha_recording_labels WHERE recording_id = ?', (recording_id,))

            self._active = None
            cat_code, cat_label = _stop_reason_category(STATE_SAVED, rec['stop_reason'])
            self._last_outcome = {
                'recording_id': recording_id,
                'recording_uid': rec['recording_uid'],
                'name': rec['name'],
                'status': STATE_SAVED,
                'sensors': frozen_sensors,
                'label_entity': rec['label_entity'],
                'connection_identity': rec['connection_identity'],
                'started_at': rec['started_at'],
                'stopped_at': rec['stopped_at'],
                'last_committed_ts': None,
                'last_committed_at': None,
                'elapsed_s': 0.0,
                'duration_uncertain': rec['stop_reason'] == 'application_restart',
                'max_duration_s': self.max_duration_seconds,
                'max_rows': self.max_rows,
                'sample_count': len(sample_rows),
                'label_count': len(labels_list),
                'current_label': labels_list[-1][1] if labels_list else None,
                'per_sensor_counts': {e: len(grouped_samples[e]) for e in frozen_sensors},
                'per_sensor_status': {e: 'saved' for e in frozen_sensors},
                'missing_sensors': [],
                'finalizable': False,
                'invalid_events': rec['invalid_events'],
                'unavailable_events': rec['unavailable_events'],
                'duplicate_events': rec['duplicate_events'],
                'out_of_order_events': rec['out_of_order_events'],
                'ignored_events': rec['ignored_events'],
                'stop_reason': rec['stop_reason'],
                'stop_reason_text': _stop_reason_description(rec['stop_reason']),
                'stop_category': cat_code,
                'stop_category_label': cat_label,
                'error_message': None,
                'finalized_session_id': sid,
            }
            return sid

    def discard_recording(self, recording_id: int, confirm: str) -> None:
        """Explicitly confirm and delete a stopped/interrupted draft without touching experiments or aliases."""
        if confirm != 'yes':
            raise RecordingError('Discard confirmation checkbox must be checked.', 400)
        with self._lock:
            if self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES:
                raise RecordingError('Stop the active recording before discarding it.', 409)
            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=self.stop_wait_seconds)
                if self._worker_thread.is_alive():
                    raise RecordingError('Recording worker is still finishing shutdown; retry shortly.', 409)
                self._worker_thread = None
            with closing(self._db_factory()) as conn, conn:
                self._reconcile_orphaned_active_rows_locked(conn)
                rec = conn.execute('SELECT * FROM ha_recordings WHERE id = ?', (recording_id,)).fetchone()
                if not rec:
                    raise RecordingError('Recording draft not found.', 404)
                if rec['status'] not in PENDING_DRAFT_STATES:
                    raise RecordingError(f'Recording in status "{rec["status"]}" cannot be discarded.', 400)
                conn.execute('DELETE FROM ha_recording_samples WHERE recording_id = ?', (recording_id,))
                conn.execute('DELETE FROM ha_recording_labels WHERE recording_id = ?', (recording_id,))
                conn.execute(
                    'DELETE FROM ha_recordings WHERE id = ? AND status IN (?, ?)',
                    (recording_id, STATE_STOPPED, STATE_INTERRUPTED),
                )
            self._active = None
            self._last_outcome = {
                'recording_id': None,
                'recording_uid': None,
                'name': rec['name'],
                'status': STATE_DISCARDED,
                'sensors': [],
                'label_entity': None,
                'connection_identity': None,
                'started_at': None,
                'stopped_at': None,
                'elapsed_s': 0.0,
                'max_duration_s': self.max_duration_seconds,
                'max_rows': self.max_rows,
                'sample_count': 0,
                'label_count': 0,
                'current_label': None,
                'per_sensor_counts': {},
                'per_sensor_status': {},
                'invalid_events': 0,
                'unavailable_events': 0,
                'duplicate_events': 0,
                'out_of_order_events': 0,
                'ignored_events': 0,
                'stop_reason': None,
                'stop_reason_text': 'Recording draft discarded.',
                'error_message': None,
                'finalized_session_id': None,
            }

    def _worker_main(
        self,
        rec_id: int,
        ha_cfg: dict[str, Any],
        token: str,
        ssl_ctx: Any,
        frozen_sensors: list[str],
        label_entity: str,
    ) -> None:
        try:
            asyncio.run(self._async_record(rec_id, ha_cfg, token, ssl_ctx, frozen_sensors, label_entity))
        except Exception as exc:
            # Safety net if asyncio.run raises unexpectedly
            with self._lock:
                if self._active is not None and self._active['status'] == STATE_STARTING:
                    self._preflight_error = f'Recording worker failed unexpectedly during preflight.'
                    if self._ready_event is not None:
                        self._ready_event.set()
                elif self._active is not None and self._active['status'] in ACTIVE_RECORDING_STATES:
                    self._active['status'] = STATE_INTERRUPTED
                    self._active['stop_reason'] = 'protocol_error'
                    self._active['stop_reason_text'] = _stop_reason_description('protocol_error')
                    self._active['error_message'] = 'Recording worker terminated unexpectedly.'
            if self._stopped_event is not None:
                self._stopped_event.set()
        finally:
            token = ''
            with self._lock:
                self._loop = None
                self._async_stop_event = None
                if self._active is not None and self._active['status'] in PENDING_DRAFT_STATES:
                    self._worker_thread = None

    async def _async_record(
        self,
        rec_id: int,
        ha_cfg: dict[str, Any],
        token: str,
        ssl_ctx: Any,
        frozen_sensors: list[str],
        label_entity: str,
    ) -> None:
        loop = asyncio.get_running_loop()
        async_stop = asyncio.Event()
        with self._lock:
            self._loop = loop
            self._async_stop_event = async_stop
            if self._stop_event is not None and self._stop_event.is_set():
                async_stop.set()

        ws_endpoint = ha_cfg['ws_endpoint']
        connect_kwargs: dict[str, Any] = {
            'proxy': None,
            'compression': None,
            'open_timeout': self.connect_timeout,
            'close_timeout': self.close_timeout,
            'ping_interval': self.ping_interval,
            'ping_timeout': self.ping_timeout,
            'max_size': HA_MAX_MESSAGE_BYTES,
            'max_queue': 16,
            'logger': _HA_WS_LOGGER,
        }
        if ssl_ctx is not None:
            connect_kwargs['ssl'] = ssl_ctx

        stage = ['connect']
        ws = None
        entered_recording = False
        entity_ids = list(frozen_sensors) + [label_entity]
        sensor_set = set(frozen_sensors)

        pending_samples: list[tuple[int, str, float, float, float]] = []
        pending_labels: list[tuple[int, float, str, float]] = []
        seen_samples: dict[str, dict[float, float]] = defaultdict(dict)
        last_sample_ts: dict[str, float] = {}
        seen_labels: dict[float, str] = {}
        last_label_ts: float | None = None

        counters = {
            'sample_count': 0,
            'label_count': 0,
            'invalid_events': 0,
            'unavailable_events': 0,
            'duplicate_events': 0,
            'out_of_order_events': 0,
            'ignored_events': 0,
        }
        per_sensor_counts = {e: 0 for e in frozen_sensors}
        per_sensor_status: dict[str, str] = {}
        current_label: str | None = None
        stop_reason: str | None = None
        error_message: str | None = None
        interrupted = False

        def flush_batch(final_status: str | None = None, stopped_at: str | None = None, stopped_ts: float | None = None) -> None:
            with closing(self._db_factory()) as conn, conn:
                if pending_samples:
                    conn.executemany(
                        'INSERT INTO ha_recording_samples(recording_id, entity, ts, score, received_ts) VALUES(?,?,?,?,?)',
                        pending_samples,
                    )
                    pending_samples.clear()
                if pending_labels:
                    conn.executemany(
                        'INSERT INTO ha_recording_labels(recording_id, ts, room, received_ts) VALUES(?,?,?,?)',
                        pending_labels,
                    )
                    pending_labels.clear()
                if final_status is not None:
                    conn.execute(
                        'UPDATE ha_recordings SET status=?, stopped_at=?, stopped_ts=?, stop_reason=?, error_message=?, '
                        'invalid_events=?, unavailable_events=?, duplicate_events=?, out_of_order_events=?, '
                        'ignored_events=?, sample_count=?, label_count=? WHERE id=?',
                        (
                            final_status,
                            stopped_at,
                            stopped_ts,
                            stop_reason,
                            error_message,
                            counters['invalid_events'],
                            counters['unavailable_events'],
                            counters['duplicate_events'],
                            counters['out_of_order_events'],
                            counters['ignored_events'],
                            counters['sample_count'],
                            counters['label_count'],
                            rec_id,
                        ),
                    )
                else:
                    conn.execute(
                        'UPDATE ha_recordings SET invalid_events=?, unavailable_events=?, duplicate_events=?, '
                        'out_of_order_events=?, ignored_events=?, sample_count=?, label_count=? WHERE id=?',
                        (
                            counters['invalid_events'],
                            counters['unavailable_events'],
                            counters['duplicate_events'],
                            counters['out_of_order_events'],
                            counters['ignored_events'],
                            counters['sample_count'],
                            counters['label_count'],
                            rec_id,
                        ),
                    )

        try:
            ws = await _NoRedirectConnect(ws_endpoint, **connect_kwargs)
            auth_outcome, _ha_ver = await _authenticate_ws(
                ws,
                token,
                auth_timeout=self.auth_timeout,
                auth_max_bytes=HA_MAX_MESSAGE_BYTES,
                stage=stage,
            )
            if auth_outcome != 'auth_ok':
                raise HAPreflightError(
                    'Home Assistant rejected the access token (auth_invalid). '
                    'Verify the token in CSI_HA_TOKEN_FILE is active.'
                )

            stage[0] = 'discovery_reply'
            snapshot_added = await open_ha_subscription(
                ws,
                entity_ids,
                request_id=1,
                sub_timeout=self.subscription_timeout,
                sub_max_bytes=self.subscription_max_bytes,
            )
            initial_label, sensor_statuses = validate_subscription_preflight(
                snapshot_added,
                frozen_sensors,
                label_entity,
                secret=token,
            )
            per_sensor_status.update(sensor_statuses)
            current_label = initial_label

            # Check if stop was already requested right at end of preflight
            if async_stop.is_set():
                raise HAPreflightError('Recording cancelled before collection started.')

            started_at = _utc_now_str()
            started_ts = time.time()
            mono_start = time.monotonic()
            with closing(self._db_factory()) as conn, conn:
                conn.execute(
                    'UPDATE ha_recordings SET status = ?, started_at = ?, started_ts = ? WHERE id = ?',
                    (STATE_RECORDING, started_at, started_ts, rec_id),
                )

            with self._lock:
                if self._active is not None:
                    self._active['status'] = STATE_RECORDING
                    self._active['started_at'] = started_at
                    self._active['started_ts'] = started_ts
                    self._active['mono_start'] = mono_start
                    self._active['current_label'] = current_label
                    self._active['per_sensor_status'] = dict(per_sensor_status)
                entered_recording = True
                if self._ready_event is not None:
                    self._ready_event.set()

            last_flush = mono_start
            recv_task: asyncio.Task | None = None
            stop_task = asyncio.create_task(async_stop.wait())

            try:
                while True:
                    if async_stop.is_set():
                        with self._lock:
                            req_reason = self._requested_stop_reason
                        if req_reason == 'application_shutdown':
                            interrupted = True
                            stop_reason = 'application_shutdown'
                            error_message = _stop_reason_description('application_shutdown')
                        else:
                            stop_reason = req_reason or 'manual_stop'
                        break

                    now_mono = time.monotonic()
                    if now_mono - mono_start >= self.max_duration_seconds:
                        stop_reason = 'duration_limit_reached'
                        break

                    if counters['sample_count'] + counters['label_count'] >= self.max_rows:
                        stop_reason = 'row_limit_reached'
                        break

                    if recv_task is None:
                        recv_task = asyncio.create_task(ws.recv())

                    wait_timeout = min(
                        0.25,
                        max(0.01, self.max_duration_seconds - (now_mono - mono_start)),
                    )
                    done, _ = await asyncio.wait(
                        {recv_task, stop_task},
                        timeout=wait_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if stop_task in done or async_stop.is_set():
                        continue

                    if recv_task in done:
                        raw_msg = recv_task.result()
                        recv_task = None
                        received_ts = time.time()

                        if not isinstance(raw_msg, str):
                            interrupted = True
                            stop_reason = 'protocol_error'
                            error_message = 'Home Assistant sent unexpected binary data during recording.'
                            break
                        try:
                            msg = json.loads(raw_msg)
                        except json.JSONDecodeError:
                            interrupted = True
                            stop_reason = 'protocol_error'
                            error_message = 'Home Assistant sent malformed JSON during recording.'
                            break

                        if not isinstance(msg, dict):
                            interrupted = True
                            stop_reason = 'protocol_error'
                            error_message = 'Home Assistant sent an unexpected message structure during recording.'
                            break

                        msg_id = msg.get('id')
                        if msg.get('type') != 'event' or isinstance(msg_id, bool) or msg_id != 1:
                            interrupted = True
                            stop_reason = 'protocol_error'
                            error_message = 'Received unexpected non-subscription message from Home Assistant.'
                            break

                        ev = msg.get('event')
                        if not isinstance(ev, dict):
                            interrupted = True
                            stop_reason = 'protocol_error'
                            error_message = 'Subscription event was missing the event payload.'
                            break

                        # 1. Process removed entities ('r')
                        removed = ev.get('r')
                        if isinstance(removed, list):
                            for rem_eid in removed:
                                if rem_eid == label_entity:
                                    interrupted = True
                                    stop_reason = 'helper_unavailable'
                                    error_message = _stop_reason_description('helper_unavailable')
                                    break
                                if rem_eid in sensor_set:
                                    per_sensor_status[rem_eid] = 'removed'
                                    counters['unavailable_events'] += 1
                                elif isinstance(rem_eid, str):
                                    counters['ignored_events'] += 1
                            if interrupted:
                                break

                        # 2. Process added ('a') and changed ('c') updates
                        updates: list[tuple[str, dict[str, Any]]] = []
                        added_map = ev.get('a')
                        if isinstance(added_map, dict):
                            for eid, state_obj in added_map.items():
                                if isinstance(eid, str) and isinstance(state_obj, dict):
                                    updates.append((eid, state_obj))
                        changed_map = ev.get('c')
                        if isinstance(changed_map, dict):
                            for eid, delta_obj in changed_map.items():
                                if not isinstance(eid, str) or not isinstance(delta_obj, dict):
                                    counters['invalid_events'] += 1
                                    continue
                                plus = delta_obj.get('+')
                                if isinstance(plus, dict):
                                    updates.append((eid, plus))

                        for eid, payload in updates:
                            if counters['sample_count'] + counters['label_count'] >= self.max_rows:
                                stop_reason = 'row_limit_reached'
                                break

                            if eid not in sensor_set and eid != label_entity:
                                counters['ignored_events'] += 1
                                continue

                            # Attribute-only update: 's' is absent -> ignore without counting as sample/label
                            if 's' not in payload:
                                continue

                            ts = parse_ha_timestamp(payload.get('lc'))
                            if eid in sensor_set:
                                avail, valid_score = parse_movement_score_state(payload.get('s'))
                                if avail in {'unavailable', 'unknown'}:
                                    per_sensor_status[eid] = avail
                                    counters['unavailable_events'] += 1
                                    continue
                                if not valid_score or ts is None:
                                    per_sensor_status[eid] = 'invalid_state' if not valid_score else per_sensor_status.get(eid, 'available')
                                    counters['invalid_events'] += 1
                                    continue

                                per_sensor_status[eid] = 'available'
                                score = float(str(payload.get('s')).strip())
                                prev_val = seen_samples[eid].get(ts)
                                if prev_val is not None:
                                    counters['duplicate_events'] += 1
                                    if prev_val != score:
                                        counters['invalid_events'] += 1
                                    continue

                                prev_ts = last_sample_ts.get(eid)
                                if prev_ts is not None and ts < prev_ts:
                                    counters['out_of_order_events'] += 1
                                else:
                                    last_sample_ts[eid] = ts
                                seen_samples[eid][ts] = score
                                pending_samples.append((rec_id, eid, ts, score, received_ts))
                                counters['sample_count'] += 1
                                per_sensor_counts[eid] += 1

                            else:
                                # Training-location helper state change
                                raw_room = payload.get('s')
                                if not isinstance(raw_room, str):
                                    interrupted = True
                                    stop_reason = 'helper_invalid'
                                    error_message = _stop_reason_description('helper_invalid')
                                    break
                                cleaned_room = _sanitize_display_text(raw_room, HA_MAX_LABEL_LENGTH + 1, token) or ''
                                folded = cleaned_room.casefold()
                                if folded in {'unavailable', 'unknown'}:
                                    interrupted = True
                                    stop_reason = 'helper_unavailable'
                                    error_message = _stop_reason_description('helper_unavailable')
                                    break
                                if not cleaned_room or len(cleaned_room) > HA_MAX_LABEL_LENGTH or ts is None:
                                    interrupted = True
                                    stop_reason = 'helper_invalid'
                                    error_message = _stop_reason_description('helper_invalid')
                                    break

                                prev_room = seen_labels.get(ts)
                                if prev_room is not None:
                                    counters['duplicate_events'] += 1
                                    if prev_room != cleaned_room:
                                        counters['invalid_events'] += 1
                                    continue

                                if last_label_ts is not None and ts < last_label_ts:
                                    counters['out_of_order_events'] += 1
                                else:
                                    last_label_ts = ts
                                seen_labels[ts] = cleaned_room
                                current_label = cleaned_room
                                pending_labels.append((rec_id, ts, cleaned_room, received_ts))
                                counters['label_count'] += 1

                        if interrupted or stop_reason == 'row_limit_reached':
                            break

                    # Flush incremental transaction batch when batch size or flush interval reached
                    now_after = time.monotonic()
                    if (
                        len(pending_samples) + len(pending_labels) >= self.batch_size
                        or (now_after - last_flush >= self.flush_interval_seconds and (pending_samples or pending_labels))
                    ):
                        try:
                            flush_batch()
                        except sqlite3.Error:
                            interrupted = True
                            stop_reason = 'database_error'
                            error_message = _stop_reason_description('database_error')
                            break
                        last_flush = now_after

                    with self._lock:
                        if self._active is not None:
                            self._active.update({
                                'sample_count': counters['sample_count'],
                                'label_count': counters['label_count'],
                                'current_label': current_label,
                                'per_sensor_counts': dict(per_sensor_counts),
                                'per_sensor_status': dict(per_sensor_status),
                                'invalid_events': counters['invalid_events'],
                                'unavailable_events': counters['unavailable_events'],
                                'duplicate_events': counters['duplicate_events'],
                                'out_of_order_events': counters['out_of_order_events'],
                                'ignored_events': counters['ignored_events'],
                            })
            finally:
                if recv_task is not None and not recv_task.done():
                    recv_task.cancel()
                    try:
                        await recv_task
                    except BaseException:
                        pass
                if not stop_task.done():
                    stop_task.cancel()
                    try:
                        await stop_task
                    except BaseException:
                        pass

        except HAPreflightError as exc:
            with self._lock:
                self._preflight_error = exc.message
                if self._ready_event is not None:
                    self._ready_event.set()
            if ws is not None:
                await unsubscribe_and_close(ws, timeout=self.close_timeout)
            return
        except Exception as exc:
            mapped = _map_ws_exception(
                exc,
                stage=stage[0],
                cfg=ha_cfg,
                tested_at=_utc_now_str(),
                token=token,
            )
            if not entered_recording:
                with self._lock:
                    self._preflight_error = mapped['message']
                    if self._ready_event is not None:
                        self._ready_event.set()
                if ws is not None:
                    await unsubscribe_and_close(ws, timeout=self.close_timeout)
                return
            interrupted = True
            stop_reason = 'connection_lost'
            error_message = mapped['message']

        # Reached after entered_recording == True (clean stop or interruption)
        if not interrupted:
            with self._lock:
                if self._active is not None:
                    self._active['status'] = STATE_STOPPING
            if ws is not None:
                await unsubscribe_and_close(ws, timeout=self.close_timeout)
        else:
            if ws is not None:
                try:
                    await asyncio.wait_for(ws.close(), timeout=min(1.0, self.close_timeout))
                except Exception:
                    try:
                        if getattr(ws, 'transport', None) is not None:
                            ws.transport.abort()
                    except Exception:
                        pass

        final_status = STATE_INTERRUPTED if interrupted else STATE_STOPPED
        stopped_at = _utc_now_str()
        stopped_ts = time.time()
        try:
            flush_batch(final_status=final_status, stopped_at=stopped_at, stopped_ts=stopped_ts)
        except sqlite3.Error:
            final_status = STATE_INTERRUPTED
            stop_reason = 'database_error'
            error_message = _stop_reason_description('database_error')

        with self._lock:
            if self._active is not None:
                cat_code, cat_label = _stop_reason_category(final_status, stop_reason)
                ts_vals = [float(max(seen_labels))] if seen_labels else []
                for d in seen_samples.values():
                    if d:
                        ts_vals.append(max(d))
                last_comm = max(ts_vals) if ts_vals else None
                self._active.update({
                    'status': final_status,
                    'stopped_at': stopped_at,
                    'stopped_ts': stopped_ts,
                    'last_committed_ts': last_comm,
                    'last_committed_at': _fmt_utc_ts(last_comm),
                    'sample_count': counters['sample_count'],
                    'label_count': counters['label_count'],
                    'current_label': current_label,
                    'per_sensor_counts': dict(per_sensor_counts),
                    'per_sensor_status': dict(per_sensor_status),
                    'invalid_events': counters['invalid_events'],
                    'unavailable_events': counters['unavailable_events'],
                    'duplicate_events': counters['duplicate_events'],
                    'out_of_order_events': counters['out_of_order_events'],
                    'ignored_events': counters['ignored_events'],
                    'stop_reason': stop_reason,
                    'stop_reason_text': _stop_reason_description(stop_reason),
                    'stop_category': cat_code,
                    'stop_category_label': cat_label,
                    'duration_uncertain': stop_reason == 'application_restart',
                    'error_message': error_message,
                })
            if self._stopped_event is not None:
                self._stopped_event.set()
