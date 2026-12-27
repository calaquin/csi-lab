"""Minimal, security-hardened Home Assistant WebSocket connection client (Phase 0.3A)."""
from __future__ import annotations

import asyncio
import errno
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect as _ws_connect
from websockets.exceptions import (
    ConnectionClosed,
    InvalidHandshake,
    InvalidStatus,
    PayloadTooBig,
    WebSocketException,
)

ENV_HA_URL = 'CSI_HA_URL'
ENV_HA_TOKEN_FILE = 'CSI_HA_TOKEN_FILE'
ENV_HA_CA_FILE = 'CSI_HA_CA_FILE'
ENV_HA_ALLOW_INSECURE_LOOPBACK = 'CSI_HA_ALLOW_INSECURE_LOOPBACK'
ENV_HA_ALLOW_INSECURE_LAN = 'CSI_HA_ALLOW_INSECURE_LAN'

PLAINTEXT_WARNING_MESSAGE = (
    'Unencrypted local network connection. Home Assistant credentials and transmitted data '
    'may be intercepted by other parties with access to the network.'
)

_RFC1918_NETWORKS = (
    ipaddress.IPv4Network('10.0.0.0/8'),
    ipaddress.IPv4Network('172.16.0.0/12'),
    ipaddress.IPv4Network('192.168.0.0/16'),
)
_IPV6_ULA_NETWORK = ipaddress.IPv6Network('fc00::/7')

HA_CONNECT_TIMEOUT_SECONDS = 5.0
HA_AUTH_TIMEOUT_SECONDS = 5.0
HA_CLOSE_TIMEOUT_SECONDS = 2.0
HA_TOTAL_TIMEOUT_SECONDS = 12.0
HA_MAX_MESSAGE_BYTES = 65536
HA_MAX_TOKEN_FILE_BYTES = 16384
HA_MAX_VERSION_LENGTH = 64

STATUS_NOT_CONFIGURED = 'not_configured'
STATUS_INVALID_URL = 'invalid_url'
STATUS_UNSUPPORTED_TRANSPORT = 'unsupported_transport'
STATUS_CREDENTIAL_ERROR = 'credential_error'
STATUS_DNS_ERROR = 'dns_error'
STATUS_CONNECTION_REFUSED = 'connection_refused'
STATUS_TIMEOUT = 'timeout'
STATUS_TLS_ERROR = 'tls_error'
STATUS_PROTOCOL_ERROR = 'protocol_error'
STATUS_AUTH_INVALID = 'auth_invalid'
STATUS_AUTH_OK = 'auth_ok'

_STATUS_LABELS = {
    STATUS_NOT_CONFIGURED: 'Integration not configured',
    STATUS_INVALID_URL: 'Invalid server URL',
    STATUS_UNSUPPORTED_TRANSPORT: 'Unsupported or insecure transport',
    STATUS_CREDENTIAL_ERROR: 'Missing or unreadable credential file',
    STATUS_DNS_ERROR: 'DNS resolution failed',
    STATUS_CONNECTION_REFUSED: 'Connection refused',
    STATUS_TIMEOUT: 'Connection or authentication timeout',
    STATUS_TLS_ERROR: 'TLS verification failed',
    STATUS_PROTOCOL_ERROR: 'Unexpected WebSocket or protocol response',
    STATUS_AUTH_INVALID: 'Authentication rejected',
    STATUS_AUTH_OK: 'Authentication succeeded (connection closed)',
}

_REDIRECT_STATUS_CODES = frozenset({300, 301, 302, 303, 307, 308})
_BEARER_RE = re.compile(r'(?i)(bearer\s+)[^\s"\']+')
_ACCESS_TOKEN_JSON_RE = re.compile(r'(?i)("access_token"\s*:\s*")[^"]*(")')

# Dedicated non-propagating logger so WebSocket auth frames are never emitted to application logs.
_HA_WS_LOGGER = logging.getLogger('csi_lab.ha_ws')
_HA_WS_LOGGER.setLevel(logging.CRITICAL + 1)
_HA_WS_LOGGER.propagate = False
if not _HA_WS_LOGGER.handlers:
    _HA_WS_LOGGER.addHandler(logging.NullHandler())


class HAConfigError(Exception):
    """Sanitized configuration or validation error mapped to a diagnostic code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _HAProtocolError(Exception):
    """Sanitized WebSocket protocol error raised during handshake validation."""


class _NoRedirectConnect(_ws_connect):
    """WebSocket client wrapper that refuses to follow HTTP redirects."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def parse_bool_env(value: str | None) -> bool:
    """Parse an explicit boolean environment flag strictly."""
    if value is None:
        return False
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def sanitize_text(text: str, secret: str | None = None) -> str:
    """Scrub any token material or bearer-style patterns from diagnostic text."""
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(secret, '[REDACTED]')
    cleaned = _BEARER_RE.sub(r'\1[REDACTED]', cleaned)
    cleaned = _ACCESS_TOKEN_JSON_RE.sub(r'\1[REDACTED]\2', cleaned)
    return cleaned


def _sanitize_ha_version(raw: Any, secret: str | None = None) -> str | None:
    """Validate and sanitize an optional Home Assistant version string."""
    if not isinstance(raw, str):
        return None
    cleaned = ''.join(ch for ch in raw.strip() if 32 <= ord(ch) < 127)
    cleaned = sanitize_text(cleaned, secret)
    if not cleaned:
        return None
    return cleaned[:HA_MAX_VERSION_LENGTH]


def _is_loopback_host(host: str) -> bool:
    """Return True only when host is an explicit loopback IP literal or 'localhost'."""
    if '%' in host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == 'localhost'


def _is_private_lan_ip(host: str) -> bool:
    """Return True only for literal RFC 1918 IPv4 or IPv6 ULA (fc00::/7) addresses."""
    if '%' in host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _RFC1918_NETWORKS)
    return ip in _IPV6_ULA_NETWORK


def validate_ha_url(
    raw_url: str,
    allow_insecure_loopback: bool = False,
    allow_insecure_lan: bool = False,
) -> tuple[str, str, bool]:
    """Validate CSI_HA_URL and deterministically derive (sanitized_url, ws_endpoint, is_secure)."""
    if not raw_url or not raw_url.strip():
        raise HAConfigError(STATUS_NOT_CONFIGURED, 'Home Assistant server URL (CSI_HA_URL) is not configured.')

    candidate = raw_url.strip()
    if any(ord(c) <= 32 or ord(c) == 127 for c in candidate):
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must not contain whitespace or control characters.')

    if '://' not in candidate:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must include a scheme (https://).')

    parsed = urllib.parse.urlsplit(candidate)
    scheme = parsed.scheme.lower()
    if not scheme:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must include a scheme (https://).')

    if parsed.username is not None or parsed.password is not None or '@' in parsed.netloc:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must not contain embedded credentials.')

    if parsed.query or '?' in candidate:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must not contain query parameters.')

    if parsed.fragment or '#' in candidate:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must not contain URL fragments.')

    if scheme not in {'https', 'wss', 'http', 'ws'}:
        raise HAConfigError(
            STATUS_UNSUPPORTED_TRANSPORT,
            'Unsupported server URL scheme. Use https:// (or wss://) with verified TLS.',
        )

    if not parsed.netloc or parsed.netloc.endswith(':'):
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must specify a valid host (and optional numeric port).')

    host = parsed.hostname
    if not host:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL must include a valid hostname or IP address.')

    try:
        port = parsed.port
    except ValueError as exc:
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL specifies an invalid port number.') from exc
    if port is not None and not (1 <= port <= 65535):
        raise HAConfigError(STATUS_INVALID_URL, 'Server URL port must be between 1 and 65535.')

    path = parsed.path
    if scheme in {'https', 'http'}:
        if path not in {'', '/'}:
            raise HAConfigError(STATUS_INVALID_URL, 'Server URL must not include a path beyond "/".')
    elif path not in {'', '/', '/api/websocket'}:
        raise HAConfigError(STATUS_INVALID_URL, 'WebSocket server URL must not include an unexpected path.')

    is_secure = scheme in {'https', 'wss'}
    if not is_secure:
        if _is_loopback_host(host):
            if not allow_insecure_loopback:
                raise HAConfigError(
                    STATUS_UNSUPPORTED_TRANSPORT,
                    'Plaintext HTTP/WS is disabled. Configure an https:// URL with verified TLS '
                    '(or set CSI_HA_ALLOW_INSECURE_LOOPBACK=1 only for isolated loopback development testing).',
                )
        elif _is_private_lan_ip(host):
            if not allow_insecure_lan:
                raise HAConfigError(
                    STATUS_UNSUPPORTED_TRANSPORT,
                    'Plaintext HTTP/WS to private LAN addresses is disabled by default. '
                    'Use https:// with verified TLS, or set CSI_HA_ALLOW_INSECURE_LAN=1 to explicitly authorize '
                    'unencrypted private LAN transport.',
                )
        else:
            raise HAConfigError(
                STATUS_UNSUPPORTED_TRANSPORT,
                'Plaintext HTTP/WS is rejected for public Internet destinations, hostnames, and non-RFC1918/non-ULA '
                'addresses. Use https:// (or wss://) with verified TLS, or configure a literal RFC 1918 IPv4 or '
                'IPv6 ULA address with CSI_HA_ALLOW_INSECURE_LAN=1.',
            )

    host_part = f'[{host}]' if ':' in host else host
    netloc = f'{host_part}:{port}' if port is not None else host_part
    sanitized_url = f'{scheme}://{netloc}'
    ws_scheme = 'wss' if is_secure else 'ws'
    ws_endpoint = f'{ws_scheme}://{netloc}/api/websocket'
    return sanitized_url, ws_endpoint, is_secure


def safe_url_summary(raw_url: str) -> str:
    """Return a sanitized server address suitable for UI display without leaking credentials."""
    if not raw_url or not raw_url.strip():
        return 'Not configured'
    try:
        sanitized, _, _ = validate_ha_url(raw_url, allow_insecure_loopback=True, allow_insecure_lan=True)
        return sanitized
    except HAConfigError:
        return 'Invalid URL (redacted)'


def read_ha_token(token_file_path: str) -> str:
    """Read and validate a Home Assistant long-lived access token from a server-side file."""
    if not token_file_path or not token_file_path.strip():
        raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Home Assistant token file (CSI_HA_TOKEN_FILE) is not configured.')

    path = Path(token_file_path.strip())
    try:
        if not path.exists():
            raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant token file does not exist.')
        if path.is_dir():
            raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant token path is a directory, not a file.')
        with path.open('rb') as fh:
            raw_bytes = fh.read(HA_MAX_TOKEN_FILE_BYTES + 1)
    except HAConfigError:
        raise
    except OSError as exc:
        raise HAConfigError(
            STATUS_CREDENTIAL_ERROR,
            'Configured Home Assistant token file is unreadable by the CSI Lab service user.',
        ) from exc

    if len(raw_bytes) > HA_MAX_TOKEN_FILE_BYTES:
        raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant token file exceeds the maximum allowed size.')

    try:
        text = raw_bytes.decode('utf-8', errors='strict')
    except UnicodeDecodeError as exc:
        raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant token file is not valid UTF-8 text.') from exc

    token = text.strip()
    if not token:
        raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant token file is empty.')
    if any(ord(c) < 32 or ord(c) == 127 for c in token):
        raise HAConfigError(
            STATUS_CREDENTIAL_ERROR,
            'Configured Home Assistant token file contains invalid line breaks or control characters.',
        )
    return token


def build_ha_ssl_context(ws_endpoint: str, ca_file_path: str | None = None) -> ssl.SSLContext | None:
    """Create a strictly verifying SSLContext for wss:// endpoints."""
    if not ws_endpoint.startswith('wss://'):
        return None

    ca_str = (ca_file_path or '').strip()
    if ca_str:
        ca_path = Path(ca_str)
        try:
            if not ca_path.exists():
                raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant CA file (CSI_HA_CA_FILE) does not exist.')
            if ca_path.is_dir():
                raise HAConfigError(STATUS_CREDENTIAL_ERROR, 'Configured Home Assistant CA path is a directory, not a file.')
            with ca_path.open('rb') as fh:
                fh.read(1)
            ctx = ssl.create_default_context(cafile=str(ca_path))
        except HAConfigError:
            raise
        except ssl.SSLError as exc:
            raise HAConfigError(
                STATUS_TLS_ERROR,
                'Configured Home Assistant CA file (CSI_HA_CA_FILE) is not a valid PEM certificate bundle.',
            ) from exc
        except OSError as exc:
            raise HAConfigError(
                STATUS_CREDENTIAL_ERROR,
                'Configured Home Assistant CA file (CSI_HA_CA_FILE) is unreadable by the CSI Lab service user.',
            ) from exc
    else:
        ctx = ssl.create_default_context()

    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _config_fingerprint(
    raw_url: str,
    raw_token_file: str,
    raw_ca_file: str,
    allow_insecure_loopback: bool,
    allow_insecure_lan: bool,
) -> str:
    payload = '\n'.join([
        raw_url.strip(),
        raw_token_file.strip(),
        raw_ca_file.strip(),
        '1' if allow_insecure_loopback else '0',
        '1' if allow_insecure_lan else '0',
    ])
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def inspect_ha_config(
    url: str | None = None,
    token_file: str | None = None,
    ca_file: str | None = None,
    allow_insecure_loopback: bool | None = None,
    allow_insecure_lan: bool | None = None,
) -> dict[str, Any]:
    """Inspect Home Assistant connection configuration without reading or retaining secrets in output."""
    raw_url = (os.getenv(ENV_HA_URL, '') if url is None else url).strip()
    raw_token_file = (os.getenv(ENV_HA_TOKEN_FILE, '') if token_file is None else token_file).strip()
    raw_ca_file = (os.getenv(ENV_HA_CA_FILE, '') if ca_file is None else ca_file).strip()
    allow_loopback = (
        parse_bool_env(os.getenv(ENV_HA_ALLOW_INSECURE_LOOPBACK))
        if allow_insecure_loopback is None
        else bool(allow_insecure_loopback)
    )
    allow_lan = (
        parse_bool_env(os.getenv(ENV_HA_ALLOW_INSECURE_LAN))
        if allow_insecure_lan is None
        else bool(allow_insecure_lan)
    )

    fingerprint = _config_fingerprint(raw_url, raw_token_file, raw_ca_file, allow_loopback, allow_lan)
    ca_configured = bool(raw_ca_file)
    token_configured = bool(raw_token_file)

    if not raw_url and not raw_token_file:
        return {
            'integration': 'Home Assistant',
            'configured': False,
            'config_state': 'not_configured',
            'config_status_label': 'Not configured',
            'sanitized_url': 'Not configured',
            'ws_endpoint': None,
            'token_file_configured': False,
            'token_file_status': 'Not configured',
            'ca_file_configured': ca_configured,
            'ca_file_status': 'Configured' if ca_configured else 'Not configured',
            'transport_mode': 'unconfigured',
            'transport_security': 'Not configured',
            'secure_transport': False,
            'plaintext_warning': None,
            'error_code': STATUS_NOT_CONFIGURED,
            'error_message': (
                'Home Assistant integration is not configured. Set CSI_HA_URL and CSI_HA_TOKEN_FILE '
                'to enable explicit connection testing.'
            ),
            'config_fingerprint': fingerprint,
        }

    url_error: HAConfigError | None = None
    sanitized_url = 'Not configured'
    ws_endpoint: str | None = None
    is_secure = False
    if raw_url:
        try:
            sanitized_url, ws_endpoint, is_secure = validate_ha_url(
                raw_url,
                allow_insecure_loopback=allow_loopback,
                allow_insecure_lan=allow_lan,
            )
        except HAConfigError as exc:
            url_error = exc
            sanitized_url = safe_url_summary(raw_url)
    else:
        url_error = HAConfigError(STATUS_NOT_CONFIGURED, 'Home Assistant server URL (CSI_HA_URL) is not configured.')

    token_error: HAConfigError | None = None
    if token_configured:
        try:
            _tok = read_ha_token(raw_token_file)
            del _tok
            token_status = 'Configured (readable file)'
        except HAConfigError as exc:
            token_error = exc
            token_status = 'Configured (missing or unreadable)'
    else:
        token_error = HAConfigError(
            STATUS_CREDENTIAL_ERROR,
            'Home Assistant token file (CSI_HA_TOKEN_FILE) is not configured.',
        )
        token_status = 'Not configured'

    ca_error: HAConfigError | None = None
    ca_status = 'Not configured'
    if ca_configured:
        try:
            build_ha_ssl_context('wss://ca-check.invalid/api/websocket', raw_ca_file)
            ca_status = 'Configured (readable PEM bundle)'
        except HAConfigError as exc:
            ca_error = exc
            ca_status = 'Configured (missing, unreadable, or invalid)'

    plaintext_warning: str | None = None
    if url_error is not None:
        if url_error.code == STATUS_UNSUPPORTED_TRANSPORT:
            transport_mode = 'blocked'
            transport_security = 'Unsupported or insecure transport (blocked)'
        elif url_error.code == STATUS_NOT_CONFIGURED:
            transport_mode = 'unconfigured'
            transport_security = 'Not configured'
        else:
            transport_mode = 'blocked'
            transport_security = 'Unknown (invalid URL)'
    elif not is_secure:
        parsed_host = urllib.parse.urlsplit(sanitized_url).hostname or ''
        if _is_private_lan_ip(parsed_host):
            transport_mode = 'plaintext_lan'
            transport_security = (
                'Plaintext private LAN (unencrypted ws:// — explicitly authorized via CSI_HA_ALLOW_INSECURE_LAN=1)'
            )
        else:
            transport_mode = 'plaintext_loopback'
            transport_security = (
                'Plaintext loopback dev mode (unencrypted ws:// — explicitly authorized via CSI_HA_ALLOW_INSECURE_LOOPBACK=1)'
            )
        plaintext_warning = PLAINTEXT_WARNING_MESSAGE
    elif ca_configured:
        transport_mode = 'tls_required'
        transport_security = 'TLS verification required (custom CA bundle)'
    else:
        transport_mode = 'tls_required'
        transport_security = 'TLS verification required (system CA trust store)'

    first_error = url_error or token_error or (ca_error if (is_secure or url_error is None) else None)
    if first_error is None:
        return {
            'integration': 'Home Assistant',
            'configured': True,
            'config_state': 'configured',
            'config_status_label': 'Configured',
            'sanitized_url': sanitized_url,
            'ws_endpoint': ws_endpoint,
            'token_file_configured': token_configured,
            'token_file_status': token_status,
            'ca_file_configured': ca_configured,
            'ca_file_status': ca_status,
            'transport_mode': transport_mode,
            'transport_security': transport_security,
            'secure_transport': is_secure,
            'plaintext_warning': plaintext_warning,
            'error_code': None,
            'error_message': None,
            'config_fingerprint': fingerprint,
        }

    if not raw_url or not raw_token_file:
        config_state = 'incomplete'
        config_status_label = 'Incomplete configuration'
    else:
        config_state = 'invalid'
        config_status_label = 'Invalid configuration'

    return {
        'integration': 'Home Assistant',
        'configured': False,
        'config_state': config_state,
        'config_status_label': config_status_label,
        'sanitized_url': sanitized_url,
        'ws_endpoint': ws_endpoint,
        'token_file_configured': token_configured,
        'token_file_status': token_status,
        'ca_file_configured': ca_configured,
        'ca_file_status': ca_status,
        'transport_mode': transport_mode,
        'transport_security': transport_security,
        'secure_transport': is_secure,
        'plaintext_warning': plaintext_warning,
        'error_code': first_error.code,
        'error_message': first_error.message,
        'config_fingerprint': fingerprint,
    }


def _make_result(
    *,
    ok: bool,
    status: str,
    message: str,
    cfg: dict[str, Any],
    tested_at: str,
    ha_version: str | None = None,
    secret: str | None = None,
) -> dict[str, Any]:
    tls_verified = bool(ok and cfg['secure_transport'])
    if not cfg['secure_transport']:
        tls_verification_status = 'Not applicable — unencrypted plaintext transport'
    elif tls_verified:
        tls_verification_status = 'Verified — TLS certificate and hostname verified during handshake'
    elif status == STATUS_TLS_ERROR:
        tls_verification_status = 'Failed — TLS certificate or hostname verification failed'
    else:
        tls_verification_status = 'Not verified — handshake did not succeed'

    return {
        'integration': 'Home Assistant',
        'ok': ok,
        'status': status,
        'status_label': _STATUS_LABELS.get(status, status),
        'message': sanitize_text(message, secret),
        'ha_version': _sanitize_ha_version(ha_version, secret),
        'tested_at': tested_at,
        'sanitized_url': cfg['sanitized_url'],
        'transport_mode': cfg['transport_mode'],
        'transport_security': cfg['transport_security'],
        'tls_verified': tls_verified,
        'tls_verification_status': tls_verification_status,
        'token_file_configured': cfg['token_file_configured'],
        'config_fingerprint': cfg['config_fingerprint'],
    }


async def test_ha_connection(
    url: str | None = None,
    token_file: str | None = None,
    ca_file: str | None = None,
    allow_insecure_loopback: bool | None = None,
    allow_insecure_lan: bool | None = None,
    *,
    connect_timeout: float = HA_CONNECT_TIMEOUT_SECONDS,
    auth_timeout: float = HA_AUTH_TIMEOUT_SECONDS,
    close_timeout: float = HA_CLOSE_TIMEOUT_SECONDS,
    total_timeout: float = HA_TOTAL_TIMEOUT_SECONDS,
    max_message_bytes: int = HA_MAX_MESSAGE_BYTES,
) -> dict[str, Any]:
    """Run a bounded, one-shot Home Assistant WebSocket auth handshake test and close cleanly."""
    tested_at = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    cfg = inspect_ha_config(
        url=url,
        token_file=token_file,
        ca_file=ca_file,
        allow_insecure_loopback=allow_insecure_loopback,
        allow_insecure_lan=allow_insecure_lan,
    )
    if not cfg['configured']:
        return _make_result(
            ok=False,
            status=cfg['error_code'] or STATUS_NOT_CONFIGURED,
            message=cfg['error_message'] or 'Home Assistant integration is not configured.',
            cfg=cfg,
            tested_at=tested_at,
        )

    raw_token_file = (os.getenv(ENV_HA_TOKEN_FILE, '') if token_file is None else token_file).strip()
    raw_ca_file = (os.getenv(ENV_HA_CA_FILE, '') if ca_file is None else ca_file).strip()
    ws_endpoint = cfg['ws_endpoint']

    token: str | None = None
    try:
        token = read_ha_token(raw_token_file)
        ssl_ctx = build_ha_ssl_context(ws_endpoint, raw_ca_file)
    except HAConfigError as exc:
        return _make_result(
            ok=False,
            status=exc.code,
            message=exc.message,
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )

    connect_kwargs: dict[str, Any] = {
        'proxy': None,
        'compression': None,
        'open_timeout': connect_timeout,
        'close_timeout': close_timeout,
        'ping_interval': None,
        'ping_timeout': None,
        'max_size': max_message_bytes,
        'logger': _HA_WS_LOGGER,
    }
    if ssl_ctx is not None:
        connect_kwargs['ssl'] = ssl_ctx

    stage = 'connect'
    try:
        async with asyncio.timeout(total_timeout):
            async with _NoRedirectConnect(ws_endpoint, **connect_kwargs) as ws:
                stage = 'auth_required'
                raw_greeting = await asyncio.wait_for(ws.recv(), timeout=auth_timeout)
                if not isinstance(raw_greeting, str):
                    raise _HAProtocolError(
                        'Home Assistant WebSocket sent binary data instead of the expected JSON auth_required greeting.'
                    )
                try:
                    greeting = json.loads(raw_greeting)
                except json.JSONDecodeError as exc:
                    raise _HAProtocolError(
                        'Home Assistant WebSocket returned malformed JSON instead of auth_required.'
                    ) from exc
                if not isinstance(greeting, dict) or greeting.get('type') != 'auth_required':
                    raise _HAProtocolError(
                        'Unexpected initial WebSocket message from server (expected auth_required).'
                    )

                stage = 'auth_send'
                auth_frame = json.dumps({'type': 'auth', 'access_token': token})
                try:
                    await asyncio.wait_for(ws.send(auth_frame), timeout=auth_timeout)
                finally:
                    del auth_frame

                stage = 'auth_reply'
                raw_reply = await asyncio.wait_for(ws.recv(), timeout=auth_timeout)
                if not isinstance(raw_reply, str):
                    raise _HAProtocolError(
                        'Home Assistant WebSocket sent binary data instead of an authentication response.'
                    )
                try:
                    reply = json.loads(raw_reply)
                except json.JSONDecodeError as exc:
                    raise _HAProtocolError(
                        'Home Assistant WebSocket returned malformed JSON during authentication.'
                    ) from exc
                if not isinstance(reply, dict):
                    raise _HAProtocolError(
                        'Unexpected authentication response structure from Home Assistant WebSocket.'
                    )

                reply_type = reply.get('type')
                if reply_type == 'auth_ok':
                    ha_version = _sanitize_ha_version(reply.get('ha_version'), token)
                    stage = 'close'
                    await ws.close()
                    return _make_result(
                        ok=True,
                        status=STATUS_AUTH_OK,
                        message='Authenticated with Home Assistant WebSocket API and closed the connection cleanly.',
                        cfg=cfg,
                        tested_at=tested_at,
                        ha_version=ha_version,
                        secret=token,
                    )

                if reply_type == 'auth_invalid':
                    stage = 'close'
                    await ws.close()
                    return _make_result(
                        ok=False,
                        status=STATUS_AUTH_INVALID,
                        message=(
                            'Home Assistant rejected the access token (auth_invalid). '
                            'Verify the token in CSI_HA_TOKEN_FILE is active and not revoked.'
                        ),
                        cfg=cfg,
                        tested_at=tested_at,
                        secret=token,
                    )

                raise _HAProtocolError(
                    'Unexpected authentication response type from Home Assistant WebSocket API.'
                )
    except ssl.SSLCertVerificationError:
        return _make_result(
            ok=False,
            status=STATUS_TLS_ERROR,
            message=(
                'TLS certificate or hostname verification failed. Verify the server certificate matches '
                'the configured host and set CSI_HA_CA_FILE if using a private CA.'
            ),
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except ssl.SSLError:
        return _make_result(
            ok=False,
            status=STATUS_TLS_ERROR,
            message='TLS handshake failed while connecting to the Home Assistant endpoint.',
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except socket.gaierror:
        return _make_result(
            ok=False,
            status=STATUS_DNS_ERROR,
            message='DNS resolution failed for the configured Home Assistant hostname.',
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except ConnectionRefusedError:
        return _make_result(
            ok=False,
            status=STATUS_CONNECTION_REFUSED,
            message='Connection refused by the configured Home Assistant host and port.',
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except (TimeoutError, asyncio.TimeoutError):
        if stage == 'connect':
            msg = 'Timed out establishing a TCP/WebSocket connection to Home Assistant.'
        elif stage in {'auth_required', 'auth_send', 'auth_reply'}:
            msg = 'Timed out waiting for the Home Assistant WebSocket authentication handshake.'
        elif stage == 'close':
            msg = 'Timed out closing the Home Assistant WebSocket connection.'
        else:
            msg = 'Home Assistant connection test exceeded the allowed time budget.'
        return _make_result(
            ok=False,
            status=STATUS_TIMEOUT,
            message=msg,
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except InvalidStatus as exc:
        code = getattr(getattr(exc, 'response', None), 'status_code', None)
        if code in _REDIRECT_STATUS_CODES:
            msg = (
                'Home Assistant endpoint returned an HTTP redirect, which CSI Lab refuses to follow. '
                'Configure the direct Home Assistant server URL.'
            )
        else:
            msg = 'Server returned an unexpected HTTP status during the WebSocket upgrade handshake.'
        return _make_result(
            ok=False,
            status=STATUS_PROTOCOL_ERROR,
            message=msg,
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except PayloadTooBig:
        return _make_result(
            ok=False,
            status=STATUS_PROTOCOL_ERROR,
            message='Home Assistant WebSocket message exceeded the maximum allowed frame size.',
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except _HAProtocolError as exc:
        return _make_result(
            ok=False,
            status=STATUS_PROTOCOL_ERROR,
            message=str(exc),
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except (InvalidHandshake, ConnectionClosed, WebSocketException):
        return _make_result(
            ok=False,
            status=STATUS_PROTOCOL_ERROR,
            message='Unexpected WebSocket handshake failure or premature connection closure.',
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            status = STATUS_CONNECTION_REFUSED
            msg = 'Connection refused by the configured Home Assistant host and port.'
        elif exc.errno in {errno.ETIMEDOUT}:
            status = STATUS_TIMEOUT
            msg = 'Timed out connecting to the configured Home Assistant host.'
        else:
            status = STATUS_CONNECTION_REFUSED
            msg = 'Unable to reach the configured Home Assistant host and port.'
        return _make_result(
            ok=False,
            status=status,
            message=msg,
            cfg=cfg,
            tested_at=tested_at,
            secret=token,
        )
    finally:
        token = None
