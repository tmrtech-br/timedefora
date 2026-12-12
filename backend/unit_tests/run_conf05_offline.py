"""Run selected tests with fail-closed DNS/TCP guards (no real infrastructure)."""
import os
from pathlib import Path
import socket
import sys
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
os.environ['APP_ENV'] = 'test'
os.environ['RUN_WORKER'] = 'false'


def forbidden(*args, **kwargs):
    raise AssertionError('CONF-05: real DNS/socket forbidden')


socket.getaddrinfo = forbidden
socket.create_connection = forbidden
_original_pair, _original_connect = socket.socketpair, socket.socket.connect
_pair_context = threading.local()


def controlled_pair(*args, **kwargs):
    # Windows implements asyncio's private wakeup pipe using loopback TCP.
    _pair_context.active = True
    try:
        return _original_pair(*args, **kwargs)
    finally:
        _pair_context.active = False


def controlled_connect(sock, address):
    if getattr(_pair_context, 'active', False) and address[0] in ('127.0.0.1', '::1'):
        return _original_connect(sock, address)
    return forbidden()


socket.socketpair = controlled_pair
socket.socket.connect = controlled_connect
socket.socket.connect_ex = forbidden

import pytest

raise SystemExit(pytest.main(sys.argv[1:]))
