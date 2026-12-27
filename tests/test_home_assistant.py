"""Automated tests for Phase 0.3A Home Assistant WebSocket connection foundation."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosedOK

import home_assistant as ha
from app import CSRF, app, reset_ha_test_state


@pytest.fixture(autouse=True)
def _clean_ha_state(monkeypatch, tmp_path):
    """Ensure every test starts with clean env vars, isolated DB, and clean HA test state."""
    for var in (
        ha.ENV_HA_URL,
        ha.ENV_HA_TOKEN_FILE,
        ha.ENV_HA_CA_FILE,
        ha.ENV_HA_ALLOW_INSECURE_LOOPBACK,
        ha.ENV_HA_ALLOW_INSECURE_LAN,
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'WS_PROXY',
        'WSS_PROXY',
        'ALL_PROXY',
        'http_proxy',
        'https_proxy',
        'ws_proxy',
        'wss_proxy',
        'all_proxy',
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'csi-lab-test.sqlite3'))
    reset_ha_test_state()
    yield
    reset_ha_test_state()


def _create_test_ca_and_certs(cert_dir: Path) -> dict[str, Path]:
    """Generate a synthetic private CA, valid 127.0.0.1/localhost cert, and wrong-host cert."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ca_key = cert_dir / 'ca.key'
    ca_crt = cert_dir / 'ca.crt'
    srv_key = cert_dir / 'server.key'
    srv_csr = cert_dir / 'server.csr'
    srv_crt = cert_dir / 'server.crt'
    srv_ext = cert_dir / 'server.ext'
    bad_key = cert_dir / 'wrong.key'
    bad_csr = cert_dir / 'wrong.csr'
    bad_crt = cert_dir / 'wrong.crt'
    bad_ext = cert_dir / 'wrong.ext'

    subprocess.run(
        [
            'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
            '-keyout', str(ca_key), '-out', str(ca_crt), '-days', '2',
            '-subj', '/CN=CSI-Lab-Test-CA',
            '-addext', 'basicConstraints=critical,CA:TRUE',
            '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
        ],
        check=True,
        capture_output=True,
    )

    srv_ext.write_text(
        'basicConstraints=CA:FALSE\n'
        'subjectAltName=IP:127.0.0.1,DNS:localhost\n',
        encoding='utf-8',
    )
    subprocess.run(
        ['openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(srv_key), '-out', str(srv_csr), '-subj', '/CN=127.0.0.1'],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ['openssl', 'x509', '-req', '-in', str(srv_csr), '-CA', str(ca_crt), '-CAkey', str(ca_key), '-CAcreateserial', '-out', str(srv_crt), '-days', '2', '-extfile', str(srv_ext)],
        check=True,
        capture_output=True,
    )

    bad_ext.write_text(
        'basicConstraints=CA:FALSE\n'
        'subjectAltName=DNS:wrong.example.invalid\n',
        encoding='utf-8',
    )
    subprocess.run(
        ['openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(bad_key), '-out', str(bad_csr), '-subj', '/CN=wrong.example.invalid'],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ['openssl', 'x509', '-req', '-in', str(bad_csr), '-CA', str(ca_crt), '-CAkey', str(ca_key), '-CAcreateserial', '-out', str(bad_crt), '-days', '2', '-extfile', str(bad_ext)],
        check=True,
        capture_output=True,
    )

    return {
        'ca_crt': ca_crt,
        'srv_key': srv_key,
        'srv_crt': srv_crt,
        'bad_key': bad_key,
        'bad_crt': bad_crt,
    }


class MockHAServer:
    """Synthetic Home Assistant WebSocket server running on an isolated background thread."""

    def __init__(self, *, expected_token: str = 'synthetic-test-token-value', mode: str = 'auth_ok', ssl_context: ssl.SSLContext | None = None, redirect_target: str | None = None, ha_version: str = '2026.12.0', slow_delay: float = 0.35):
        self.expected_token = expected_token
        self.mode = mode
        self.ssl_context = ssl_context
        self.redirect_target = redirect_target
        self.ha_version = ha_version
        self.slow_delay = slow_delay

        self.port: int = 0
        self.connections: int = 0
        self.paths: list[str] = []
        self.received_messages: list[str] = []
        self.clean_closes: int = 0
        self.started_event = threading.Event()
        self.in_handler_event = threading.Event()
        self.release_handler_event = threading.Event()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_future: asyncio.Future | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        assert self.started_event.wait(timeout=5.0), 'MockHAServer failed to start'
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release_handler_event.set()
        if self._loop and self._stop_future and not self._stop_future.done():
            self._loop.call_soon_threadsafe(self._stop_future.set_result, None)
        if self._thread:
            self._thread.join(timeout=5.0)

    def _process_request(self, connection, request):
        self.paths.append(request.path)
        if self.mode == 'redirect':
            self.connections += 1
            resp = connection.respond(302, 'Redirect')
            resp.headers['Location'] = self.redirect_target or 'ws://127.0.0.1:1/api/websocket'
            return resp
        if self.mode == 'http_500':
            self.connections += 1
            return connection.respond(500, 'Server Error')
        if request.path != '/api/websocket':
            return connection.respond(404, 'Not Found')
        return None

    async def _handler(self, websocket):
        self.connections += 1
        try:
            if self.mode == 'slow_greeting':
                await asyncio.sleep(self.slow_delay)
                return
            if self.mode == 'binary_greeting':
                await websocket.send(b'\x00\x01\x02')
                return
            if self.mode == 'malformed_json_greeting':
                await websocket.send('{not-valid-json')
                return
            if self.mode == 'unexpected_greeting':
                await websocket.send(json.dumps({'type': 'pong'}))
                return
            if self.mode == 'oversized_greeting':
                await websocket.send(json.dumps({'type': 'auth_required', 'pad': 'A' * 70000}))
                return

            await websocket.send(json.dumps({'type': 'auth_required', 'ha_version': self.ha_version}))
            raw_msg = await websocket.recv()
            self.received_messages.append(raw_msg)
            msg = json.loads(raw_msg)

            if self.mode == 'slow_reply':
                self.in_handler_event.set()
                await asyncio.sleep(self.slow_delay)
                await websocket.send(json.dumps({'type': 'auth_ok', 'ha_version': self.ha_version}))
            elif self.mode == 'hold_until_released':
                self.in_handler_event.set()
                while not self.release_handler_event.is_set():
                    await asyncio.sleep(0.02)
                await websocket.send(json.dumps({'type': 'auth_ok', 'ha_version': self.ha_version}))
            elif self.mode == 'malformed_json_reply':
                await websocket.send('{bad-json')
                return
            elif self.mode == 'unexpected_reply_type':
                await websocket.send(json.dumps({'type': 'event', 'event': {}}))
                return
            elif self.mode == 'auth_invalid' or msg.get('type') != 'auth' or msg.get('access_token') != self.expected_token:
                # Deliberately include the received token in mock upstream message to verify redaction
                leaked = msg.get('access_token', '')
                await websocket.send(json.dumps({'type': 'auth_invalid', 'message': f'Invalid password for {leaked}'}))
            else:
                await websocket.send(json.dumps({'type': 'auth_ok', 'ha_version': self.ha_version}))

            # Wait for client to close cleanly; drain remaining frames until Closed
            try:
                async for extra in websocket:
                    self.received_messages.append(extra)
                self.clean_closes += 1
            except ConnectionClosedOK:
                self.clean_closes += 1
        except Exception:
            pass

    def _run(self):
        mock_logger = logging.getLogger('csi_lab.mock_ha_server')
        mock_logger.setLevel(logging.WARNING)
        mock_logger.propagate = False

        async def main():
            self._stop_future = asyncio.get_running_loop().create_future()
            async with ws_serve(
                self._handler,
                '127.0.0.1',
                0,
                ssl=self.ssl_context,
                compression=None,
                logger=mock_logger,
                process_request=self._process_request,
            ) as server:
                self.port = server.sockets[0].getsockname()[1]
                self.started_event.set()
                await self._stop_future

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(main())
        finally:
            self._loop.close()


def _write_token_file(tmp_path: Path, token: str = 'synthetic-test-token-value', name: str = 'ha_token') -> Path:
    p = tmp_path / name
    p.write_text(token + '\n', encoding='utf-8')
    p.chmod(0o600)
    return p


def test_unconfigured_integration():
    cfg = ha.inspect_ha_config()
    assert cfg['configured'] is False
    assert cfg['config_state'] == 'not_configured'
    assert cfg['error_code'] == ha.STATUS_NOT_CONFIGURED
    assert cfg['sanitized_url'] == 'Not configured'
    assert cfg['token_file_configured'] is False

    res = asyncio.run(ha.test_ha_connection())
    assert res['ok'] is False
    assert res['status'] == ha.STATUS_NOT_CONFIGURED
    assert res['ha_version'] is None


@pytest.mark.parametrize('valid_url,allow_loopback,allow_lan,expected_ws,expected_secure', [
    ('https://ha.local:8123', False, False, 'wss://ha.local:8123/api/websocket', True),
    ('https://ha.local:8123/', False, False, 'wss://ha.local:8123/api/websocket', True),
    ('https://192.168.10.20', False, False, 'wss://192.168.10.20/api/websocket', True),
    ('https://[::1]:8123/', False, False, 'wss://[::1]:8123/api/websocket', True),
    ('wss://ha.local:8123', False, False, 'wss://ha.local:8123/api/websocket', True),
    ('wss://ha.local:8123/api/websocket', False, False, 'wss://ha.local:8123/api/websocket', True),
    ('http://127.0.0.1:8123', True, False, 'ws://127.0.0.1:8123/api/websocket', False),
    ('http://localhost:8123/', True, False, 'ws://localhost:8123/api/websocket', False),
    ('ws://[::1]:8123', True, False, 'ws://[::1]:8123/api/websocket', False),
    ('http://10.0.0.5:8123', False, True, 'ws://10.0.0.5:8123/api/websocket', False),
    ('http://172.16.0.10:8123/', False, True, 'ws://172.16.0.10:8123/api/websocket', False),
    ('ws://172.31.255.254:8123', False, True, 'ws://172.31.255.254:8123/api/websocket', False),
    ('http://192.168.1.50:8123', False, True, 'ws://192.168.1.50:8123/api/websocket', False),
    ('http://[fc00::1]:8123', False, True, 'ws://[fc00::1]:8123/api/websocket', False),
    ('ws://[fd12:3456:789a::1]:8123/api/websocket', False, True, 'ws://[fd12:3456:789a::1]:8123/api/websocket', False),
])
def test_valid_urls(valid_url, allow_loopback, allow_lan, expected_ws, expected_secure):
    sanitized, ws_endpoint, is_secure = ha.validate_ha_url(
        valid_url,
        allow_insecure_loopback=allow_loopback,
        allow_insecure_lan=allow_lan,
    )
    assert ws_endpoint == expected_ws
    assert is_secure is expected_secure
    assert '@' not in sanitized and '?' not in sanitized and '#' not in sanitized


@pytest.mark.parametrize('bad_url,allow_loopback,allow_lan,expected_code', [
    ('ha.local:8123', False, False, ha.STATUS_INVALID_URL),
    ('https://', False, False, ha.STATUS_INVALID_URL),
    ('https://user:pass@ha.local:8123', False, False, ha.STATUS_INVALID_URL),
    ('https://token@ha.local:8123', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:8123?token=abc', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:8123#frag', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:8123/unexpected', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:8123/api/websocket', False, False, ha.STATUS_INVALID_URL),
    ('wss://ha.local:8123/api/other', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:99999', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:', False, False, ha.STATUS_INVALID_URL),
    ('https://ha.local:8123\nbad', False, False, ha.STATUS_INVALID_URL),
    ('ftp://ha.local:8123', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('file:///etc/passwd', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://127.0.0.1:8123', False, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('ws://127.0.0.1:8123', False, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://localhost:8123', False, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[::1]:8123', False, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    # Private LAN rejected by default unless CSI_HA_ALLOW_INSECURE_LAN=1
    ('http://10.0.0.5:8123', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://172.16.0.10:8123', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://192.168.1.50:8123', True, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('ws://192.168.1.50:8123', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[fd12:3456:789a::1]:8123', False, False, ha.STATUS_UNSUPPORTED_TRANSPORT),
    # Public IPs, hostnames, and non-RFC1918/non-ULA reserved ranges rejected even when opt-ins are enabled
    ('http://8.8.8.8:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('ws://93.184.216.34:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://11.0.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://172.15.255.255:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://172.32.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://192.167.255.255:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://192.169.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://100.64.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://169.254.169.254:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://192.0.2.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://198.18.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://0.0.0.0:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://224.0.0.1:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[fe80::1]:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[2001:db8::1]:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[2606:4700::1]:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://[::ffff:192.168.1.10]:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://homeassistant.local:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://host.docker.internal:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
    ('http://example.com:8123', True, True, ha.STATUS_UNSUPPORTED_TRANSPORT),
])
def test_invalid_urls_and_unsupported_transports(bad_url, allow_loopback, allow_lan, expected_code):
    with pytest.raises(ha.HAConfigError) as exc_info:
        ha.validate_ha_url(
            bad_url,
            allow_insecure_loopback=allow_loopback,
            allow_insecure_lan=allow_lan,
        )
    assert exc_info.value.code == expected_code
    summary = ha.safe_url_summary(bad_url)
    assert '@' not in summary and '?' not in summary and '#' not in summary
    if expected_code == ha.STATUS_INVALID_URL:
        assert summary == 'Invalid URL (redacted)'


def test_missing_and_unreadable_token_files(tmp_path):
    missing = tmp_path / 'does_not_exist'
    with pytest.raises(ha.HAConfigError) as e1:
        ha.read_ha_token(str(missing))
    assert e1.value.code == ha.STATUS_CREDENTIAL_ERROR

    directory = tmp_path / 'adir'
    directory.mkdir()
    with pytest.raises(ha.HAConfigError) as e2:
        ha.read_ha_token(str(directory))
    assert e2.value.code == ha.STATUS_CREDENTIAL_ERROR

    empty = tmp_path / 'empty'
    empty.write_text('   \n', encoding='utf-8')
    with pytest.raises(ha.HAConfigError) as e3:
        ha.read_ha_token(str(empty))
    assert e3.value.code == ha.STATUS_CREDENTIAL_ERROR

    multiline = tmp_path / 'multiline'
    multiline.write_text('line1\nline2\n', encoding='utf-8')
    with pytest.raises(ha.HAConfigError) as e4:
        ha.read_ha_token(str(multiline))
    assert e4.value.code == ha.STATUS_CREDENTIAL_ERROR

    oversized = tmp_path / 'oversized'
    oversized.write_text('x' * (ha.HA_MAX_TOKEN_FILE_BYTES + 10), encoding='utf-8')
    with pytest.raises(ha.HAConfigError) as e5:
        ha.read_ha_token(str(oversized))
    assert e5.value.code == ha.STATUS_CREDENTIAL_ERROR

    if os.geteuid() != 0:
        unreadable = tmp_path / 'unreadable'
        unreadable.write_text('secret-token', encoding='utf-8')
        unreadable.chmod(0o000)
        try:
            with pytest.raises(ha.HAConfigError) as e6:
                ha.read_ha_token(str(unreadable))
            assert e6.value.code == ha.STATUS_CREDENTIAL_ERROR
        finally:
            unreadable.chmod(0o600)


def test_successful_wss_handshake_with_custom_ca_and_clean_close(tmp_path):
    certs = _create_test_ca_and_certs(tmp_path / 'certs')
    token_file = _write_token_file(tmp_path, token='synthetic-wss-token-987')

    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=str(certs['srv_crt']), keyfile=str(certs['srv_key']))

    with MockHAServer(expected_token='synthetic-wss-token-987', mode='auth_ok', ssl_context=server_ssl, ha_version='2026.12.1') as srv:
        res = asyncio.run(
            ha.test_ha_connection(
                url=f'https://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                ca_file=str(certs['ca_crt']),
            )
        )

    assert res['ok'] is True
    assert res['status'] == ha.STATUS_AUTH_OK
    assert res['ha_version'] == '2026.12.1'
    assert srv.connections == 1
    assert srv.paths == ['/api/websocket']
    assert len(srv.received_messages) == 1
    sent_frame = json.loads(srv.received_messages[0])
    assert sent_frame == {'type': 'auth', 'access_token': 'synthetic-wss-token-987'}
    assert srv.clean_closes == 1
    assert 'synthetic-wss-token-987' not in json.dumps(res)


def test_tls_verification_failures(tmp_path):
    certs = _create_test_ca_and_certs(tmp_path / 'certs')
    token_file = _write_token_file(tmp_path)

    # 1. Server signed by private CA, client has no CSI_HA_CA_FILE
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=str(certs['srv_crt']), keyfile=str(certs['srv_key']))
    with MockHAServer(ssl_context=server_ssl) as srv:
        res1 = asyncio.run(
            ha.test_ha_connection(
                url=f'https://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                ca_file='',
            )
        )
    assert res1['ok'] is False
    assert res1['status'] == ha.STATUS_TLS_ERROR
    assert srv.connections == 0

    # 2. Server cert has wrong SAN even though CA is trusted -> hostname check must fail
    wrong_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    wrong_ssl.load_cert_chain(certfile=str(certs['bad_crt']), keyfile=str(certs['bad_key']))
    with MockHAServer(ssl_context=wrong_ssl) as srv:
        res2 = asyncio.run(
            ha.test_ha_connection(
                url=f'https://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                ca_file=str(certs['ca_crt']),
            )
        )
    assert res2['ok'] is False
    assert res2['status'] == ha.STATUS_TLS_ERROR
    assert srv.connections == 0

    # 3. Invalid CA PEM file
    bad_ca = tmp_path / 'bad_ca.crt'
    bad_ca.write_text('not-a-pem', encoding='utf-8')
    res3 = asyncio.run(
        ha.test_ha_connection(
            url='https://127.0.0.1:8123',
            token_file=str(token_file),
            ca_file=str(bad_ca),
        )
    )
    assert res3['ok'] is False
    assert res3['status'] == ha.STATUS_TLS_ERROR


def test_auth_rejection_and_token_redaction(tmp_path, caplog):
    token_file = _write_token_file(tmp_path, token='secret-alpha-token-42')
    caplog.set_level(logging.DEBUG)

    with MockHAServer(expected_token='different-token', mode='auth_invalid') as srv:
        res = asyncio.run(
            ha.test_ha_connection(
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
            )
        )

    assert res['ok'] is False
    assert res['status'] == ha.STATUS_AUTH_INVALID
    assert srv.connections == 1  # Never retries auth_invalid
    assert 'secret-alpha-token-42' not in json.dumps(res)
    for rec in caplog.records:
        assert 'secret-alpha-token-42' not in rec.getMessage()


@pytest.mark.parametrize('mode', [
    'unexpected_greeting',
    'binary_greeting',
    'malformed_json_greeting',
    'malformed_json_reply',
    'unexpected_reply_type',
    'oversized_greeting',
    'http_500',
])
def test_protocol_errors_and_oversized_messages(tmp_path, mode):
    token_file = _write_token_file(tmp_path, token='secret-proto-token')
    with MockHAServer(expected_token='secret-proto-token', mode=mode) as srv:
        res = asyncio.run(
            ha.test_ha_connection(
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
            )
        )
    assert res['ok'] is False
    assert res['status'] == ha.STATUS_PROTOCOL_ERROR
    assert 'secret-proto-token' not in json.dumps(res)


def test_timeouts_and_network_diagnostics(tmp_path):
    token_file = _write_token_file(tmp_path, token='secret-timeout-token')

    # 1. Slow auth_required -> timeout
    with MockHAServer(mode='slow_greeting', slow_delay=0.5) as srv:
        res1 = asyncio.run(
            ha.test_ha_connection(
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
                auth_timeout=0.08,
            )
        )
    assert res1['ok'] is False
    assert res1['status'] == ha.STATUS_TIMEOUT

    # 2. Slow auth_ok reply -> timeout
    with MockHAServer(expected_token='secret-timeout-token', mode='slow_reply', slow_delay=0.5) as srv:
        res2 = asyncio.run(
            ha.test_ha_connection(
                url=f'http://127.0.0.1:{srv.port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
                auth_timeout=0.08,
            )
        )
    assert res2['ok'] is False
    assert res2['status'] == ha.STATUS_TIMEOUT

    # 3. Raw TCP socket accepts and never sends HTTP response -> connect timeout
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        accepted = []

        def accept_one():
            conn, _ = sock.accept()
            accepted.append(conn)

        t = threading.Thread(target=accept_one, daemon=True)
        t.start()
        res3 = asyncio.run(
            ha.test_ha_connection(
                url=f'http://127.0.0.1:{port}',
                token_file=str(token_file),
                allow_insecure_loopback=True,
                connect_timeout=0.08,
            )
        )
        t.join(timeout=1.0)
        for conn in accepted:
            conn.close()
    assert res3['ok'] is False
    assert res3['status'] == ha.STATUS_TIMEOUT

    # 4. Connection refused on closed port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_closed:
        s_closed.bind(('127.0.0.1', 0))
        closed_port = s_closed.getsockname()[1]
    res4 = asyncio.run(
        ha.test_ha_connection(
            url=f'http://127.0.0.1:{closed_port}',
            token_file=str(token_file),
            allow_insecure_loopback=True,
        )
    )
    assert res4['ok'] is False
    assert res4['status'] == ha.STATUS_CONNECTION_REFUSED

    # 5. DNS failure on RFC 2606 reserved .invalid domain
    res5 = asyncio.run(
        ha.test_ha_connection(
            url='https://nonexistent.homeassistant.invalid:8123',
            token_file=str(token_file),
        )
    )
    assert res5['ok'] is False
    assert res5['status'] == ha.STATUS_DNS_ERROR


def test_redirect_and_proxy_safeguards(tmp_path, monkeypatch):
    token_file = _write_token_file(tmp_path, token='secret-redirect-token')

    # Target server that must NEVER be contacted via redirect
    with MockHAServer(expected_token='secret-redirect-token', mode='auth_ok') as target_srv:
        with MockHAServer(
            mode='redirect',
            redirect_target=f'ws://127.0.0.1:{target_srv.port}/api/websocket',
        ) as redir_srv:
            res_redir = asyncio.run(
                ha.test_ha_connection(
                    url=f'http://127.0.0.1:{redir_srv.port}',
                    token_file=str(token_file),
                    allow_insecure_loopback=True,
                )
            )
        assert res_redir['ok'] is False
        assert res_redir['status'] == ha.STATUS_PROTOCOL_ERROR
        assert 'redirect' in res_redir['message'].lower()
        assert redir_srv.connections == 1
        assert target_srv.connections == 0

    # Proxy trap socket that must NEVER be contacted even when proxy env vars are set
    proxy_hits = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as proxy_sock:
        proxy_sock.bind(('127.0.0.1', 0))
        proxy_sock.listen(1)
        proxy_sock.settimeout(0.2)
        proxy_port = proxy_sock.getsockname()[1]

        def watch_proxy():
            try:
                conn, _ = proxy_sock.accept()
                proxy_hits.append(True)
                conn.close()
            except OSError:
                pass

        for var in ('HTTP_PROXY', 'HTTPS_PROXY', 'WS_PROXY', 'WSS_PROXY', 'ALL_PROXY'):
            monkeypatch.setenv(var, f'http://127.0.0.1:{proxy_port}')

        t = threading.Thread(target=watch_proxy, daemon=True)
        t.start()
        with MockHAServer(expected_token='secret-redirect-token', mode='auth_ok') as direct_srv:
            res_direct = asyncio.run(
                ha.test_ha_connection(
                    url=f'http://127.0.0.1:{direct_srv.port}',
                    token_file=str(token_file),
                    allow_insecure_loopback=True,
                )
            )
        t.join(timeout=1.0)
        assert res_direct['ok'] is True
        assert proxy_hits == []


def test_connections_ui_csrf_and_no_auto_connect(tmp_path, monkeypatch):
    certs = _create_test_ca_and_certs(tmp_path / 'certs')
    token_file = _write_token_file(tmp_path, token='ui-secret-token-xyz')

    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=str(certs['srv_crt']), keyfile=str(certs['srv_key']))

    with MockHAServer(expected_token='ui-secret-token-xyz', mode='auth_ok', ssl_context=server_ssl, ha_version='2026.12.5') as srv:
        monkeypatch.setenv(ha.ENV_HA_URL, f'https://127.0.0.1:{srv.port}')
        monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))
        monkeypatch.setenv(ha.ENV_HA_CA_FILE, str(certs['ca_crt']))

        client = TestClient(app)

        # Navigation & page rendering must NEVER auto-connect
        home = client.get('/')
        assert home.status_code == 200
        assert '<a href="/compare">Compare</a><a href="/connections">Connections</a><a href="/about">About</a>' in home.text

        conn_page = client.get('/connections')
        assert conn_page.status_code == 200
        assert 'href="/connections" aria-current="page">Connections</a>' in conn_page.text
        assert f'https://127.0.0.1:{srv.port}' in conn_page.text
        assert 'Home Assistant' in conn_page.text
        assert 'Configured' in conn_page.text
        assert 'TLS verification required' in conn_page.text
        assert 'Pending — TLS certificate and hostname verification runs on Test connection' in conn_page.text
        assert ha.PLAINTEXT_WARNING_MESSAGE not in conn_page.text
        assert 'Not tested yet' in conn_page.text
        assert 'Test connection' in conn_page.text
        assert 'Disconnect' not in conn_page.text
        assert 'ui-secret-token-xyz' not in conn_page.text
        assert '/static/connections.js' in conn_page.text
        assert client.get('/static/connections.js').status_code == 200
        csp = conn_page.headers['content-security-policy']
        assert "script-src 'self'" in csp
        assert 'unsafe-inline' not in csp.split('script-src')[1].split(';')[0]
        assert srv.connections == 0

        # CSRF check on POST /connections/test
        bad_csrf = client.post('/connections/test', data={'token': 'invalid-csrf'})
        assert bad_csrf.status_code == 403
        assert srv.connections == 0

        # Explicit test via CSRF-protected POST
        ok_resp = client.post('/connections/test', data={'token': CSRF}, follow_redirects=False)
        assert ok_resp.status_code == 303
        assert ok_resp.headers['location'] == '/connections'
        assert srv.connections == 1

        after_page = client.get('/connections')
        assert after_page.status_code == 200
        assert 'Authentication succeeded (connection closed)' in after_page.text
        assert 'Verified — TLS certificate and hostname verified during handshake' in after_page.text
        assert '2026.12.5' in after_page.text
        assert 'No persistent WebSocket connection remains open' in after_page.text
        assert 'ui-secret-token-xyz' not in after_page.text


def test_concurrent_connection_test_limit(tmp_path, monkeypatch):
    token_file = _write_token_file(tmp_path, token='concurrent-secret-token')
    with MockHAServer(expected_token='concurrent-secret-token', mode='hold_until_released') as srv:
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv.port}')
        monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))
        monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LOOPBACK, '1')

        c1 = TestClient(app)
        c2 = TestClient(app)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(c1.post, '/connections/test', data={'token': CSRF}, follow_redirects=False)
            assert srv.in_handler_event.wait(timeout=3.0), 'First connection did not reach handler'
            f2 = pool.submit(c2.post, '/connections/test', data={'token': CSRF}, follow_redirects=False)
            r2 = f2.result(timeout=3.0)
            srv.release_handler_event.set()
            r1 = f1.result(timeout=3.0)

        assert r1.status_code == 303
        assert r2.status_code == 429
        assert srv.connections == 1


def test_offline_compatibility_and_no_db_mutation(tmp_path, monkeypatch):
    db_path = tmp_path / 'offline.sqlite3'
    monkeypatch.setenv('CSI_DB', str(db_path))
    client = TestClient(app)

    # Import a synthetic experiment offline
    csv_bytes = b'''entity_id,state,last_changed
input_select.csi_training_location,Lab,2026-12-23T12:00:00Z
sensor.a_movement_score,0.2,2026-12-23T12:00:01Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:10Z
'''
    imp = client.post(
        '/import',
        data={'name': 'Offline Exp', 'consent': 'yes', 'token': CSRF},
        files={'file': ('exp.csv', csv_bytes, 'text/csv')},
        follow_redirects=False,
    )
    assert imp.status_code == 303

    # Configure a failing HA endpoint (connection refused) and test it
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_closed:
        s_closed.bind(('127.0.0.1', 0))
        closed_port = s_closed.getsockname()[1]
    token_file = _write_token_file(tmp_path, token='offline-test-token')
    monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{closed_port}')
    monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))
    monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LOOPBACK, '1')

    res = client.post('/connections/test', data={'token': CSRF}, follow_redirects=True)
    assert res.status_code == 200
    assert 'Connection refused' in res.text

    # /health and offline experiment views must remain completely unaffected
    assert client.get('/health').json() == {'status': 'ok'}
    assert client.get(imp.headers['location']).status_code == 200

    # Verify SQLite holds only the imported experiment and zero tokens or connection records
    with closing(sqlite3.connect(db_path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert tables == {'sessions', 'samples', 'labels', 'sensor_aliases'}
        assert conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM labels').fetchone()[0] == 2
        dump = '\n'.join(conn.iterdump())
        assert 'offline-test-token' not in dump


def test_connections_ui_unconfigured_and_auth_invalid_states(tmp_path, monkeypatch):
    client = TestClient(app)

    unconf = client.get('/connections')
    assert unconf.status_code == 200
    assert 'Not configured' in unconf.text
    assert 'Not tested yet' in unconf.text
    assert 'No — Not configured' in unconf.text
    assert 'Test connection' in unconf.text

    # Clicking Test connection while unconfigured shows diagnostic cleanly without crashing
    post_unconf = client.post('/connections/test', data={'token': CSRF}, follow_redirects=True)
    assert post_unconf.status_code == 200
    assert 'Integration not configured' in post_unconf.text

    # Test auth_invalid through the web UI and verify token redaction
    token_file = _write_token_file(tmp_path, token='bad-ui-token-777')
    with MockHAServer(expected_token='other-token', mode='auth_invalid') as srv:
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv.port}')
        monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))
        monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LOOPBACK, '1')

        resp = client.post('/connections/test', data={'token': CSRF}, follow_redirects=True)
        assert resp.status_code == 200
        assert 'Authentication rejected' in resp.text
        assert 'bad-ui-token-777' not in resp.text
        assert 'Connected' not in resp.text
        assert ha.PLAINTEXT_WARNING_MESSAGE in resp.text


def test_private_lan_opt_in_warning_and_tls_preservation(tmp_path, monkeypatch):
    token_file = _write_token_file(tmp_path, token='lan-secret-token-123')
    client = TestClient(app)

    # 1. Without CSI_HA_ALLOW_INSECURE_LAN=1, private LAN HTTP is blocked by default
    monkeypatch.setenv(ha.ENV_HA_URL, 'http://192.168.1.50:8123')
    monkeypatch.setenv(ha.ENV_HA_TOKEN_FILE, str(token_file))

    blocked_page = client.get('/connections')
    assert blocked_page.status_code == 200
    assert 'Unsupported or insecure transport' in blocked_page.text
    assert 'Blocked' in blocked_page.text
    assert ha.PLAINTEXT_WARNING_MESSAGE not in blocked_page.text

    # 2. With CSI_HA_ALLOW_INSECURE_LAN=1, RFC 1918 LAN HTTP is permitted and persistent warning renders
    monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LAN, '1')
    lan_page = client.get('/connections')
    assert lan_page.status_code == 200
    assert 'http://192.168.1.50:8123' in lan_page.text
    assert 'Unencrypted private LAN' in lan_page.text
    assert ha.PLAINTEXT_WARNING_MESSAGE in lan_page.text
    assert 'lan-secret-token-123' not in lan_page.text

    # 3. Verify warning persists after a successful plaintext handshake test (using loopback mock with LAN opt-in check)
    monkeypatch.setenv(ha.ENV_HA_ALLOW_INSECURE_LOOPBACK, '1')
    with MockHAServer(expected_token='lan-secret-token-123', mode='auth_ok', ha_version='2026.12.9') as srv:
        monkeypatch.setenv(ha.ENV_HA_URL, f'http://127.0.0.1:{srv.port}')
        before_test = client.get('/connections')
        assert ha.PLAINTEXT_WARNING_MESSAGE in before_test.text
        after_test = client.post('/connections/test', data={'token': CSRF}, follow_redirects=True)
        assert after_test.status_code == 200
        assert 'Authentication succeeded (connection closed)' in after_test.text
        assert ha.PLAINTEXT_WARNING_MESSAGE in after_test.text
        assert 'Not applicable — unencrypted plaintext transport' in after_test.text

    # 4. Even when CSI_HA_ALLOW_INSECURE_LAN=1 is set, https:// MUST still enforce TLS verification (no silent downgrade)
    certs = _create_test_ca_and_certs(tmp_path / 'certs')
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=str(certs['srv_crt']), keyfile=str(certs['srv_key']))
    with MockHAServer(expected_token='lan-secret-token-123', mode='auth_ok', ssl_context=server_ssl) as tls_srv:
        monkeypatch.setenv(ha.ENV_HA_URL, f'https://127.0.0.1:{tls_srv.port}')
        monkeypatch.delenv(ha.ENV_HA_CA_FILE, raising=False)
        tls_fail_page = client.post('/connections/test', data={'token': CSRF}, follow_redirects=True)
        assert tls_fail_page.status_code == 200
        assert 'TLS verification failed' in tls_fail_page.text
        assert 'Failed — TLS certificate or hostname verification failed' in tls_fail_page.text
        assert tls_srv.connections == 0
        assert ha.PLAINTEXT_WARNING_MESSAGE not in tls_fail_page.text

    # 5. Redirects and proxies remain blocked even when CSI_HA_ALLOW_INSECURE_LAN=1 is set
    with MockHAServer(expected_token='lan-secret-token-123', mode='auth_ok') as target_srv:
        with MockHAServer(
            mode='redirect',
            redirect_target=f'ws://127.0.0.1:{target_srv.port}/api/websocket',
        ) as redir_srv:
            res_redir = asyncio.run(
                ha.test_ha_connection(
                    url=f'http://127.0.0.1:{redir_srv.port}',
                    token_file=str(token_file),
                    allow_insecure_loopback=True,
                    allow_insecure_lan=True,
                )
            )
            assert res_redir['ok'] is False
            assert res_redir['status'] == ha.STATUS_PROTOCOL_ERROR
            assert target_srv.connections == 0

