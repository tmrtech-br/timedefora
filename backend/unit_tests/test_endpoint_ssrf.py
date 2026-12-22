"""CONF-05: DNS e sockets sempre controlados, sem infraestrutura real."""
import socket
import json
from pathlib import Path
import subprocess
import sys

import httpcore
import httpx
import pytest

from app.core import endpoint_http as net
from app.core.errors import AppError
from app.services.ai_config import validate_https_endpoint
from app.routers.admin import _check_agent_endpoint


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 443))])
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **k: pytest.fail('socket real proibido'))
    monkeypatch.delenv('AGENT_ENDPOINT_ALLOWLIST', raising=False)


@pytest.mark.parametrize('validator', [validate_https_endpoint, _check_agent_endpoint])
@pytest.mark.parametrize('url', [
    'https://internal.example', 'https://127.0.0.1', 'https://169.254.169.254',
    'https://100.64.0.1', 'https://[::1]', 'https://[fc00::1]',
    'https://[::ffff:127.0.0.1]', 'https://2130706433', 'https://0177.0.0.1',
    'https://0x7f000001', 'https://user:pass@public.example',
    'http://127.0.0.1.evil.example',
])
def test_rejects_unsafe_endpoints(validator, url):
    with pytest.raises(AppError):
        validator(url)


@pytest.mark.parametrize('address', [
    'fec0::1', 'feff:ffff::1', '::', '::1', 'fc00::1', 'fe80::1',
    'ff02::1', '::ffff:127.0.0.1', '2002:0808:0808::1', '2001::1',
    '64:ff9b::a00:1', '64:ff9b:1::1', '100::1', '2001:2::1',
    '2001:db8::1', '3fff::1', '0.0.0.0', '0.1.2.3', '127.0.0.1',
    '10.0.0.1', '172.16.0.1', '192.168.0.1', '169.254.169.254',
    '100.64.0.1', '192.0.0.8', '192.0.0.170', '192.0.2.1', '198.18.0.1',
    '198.51.100.1', '203.0.113.1', '224.0.0.1', '240.0.0.1', '255.255.255.255',
])
def test_special_ip_blocks_are_not_public(address):
    assert net._allowed(address, []) is False


def test_agent_validation_explains_explicit_exception():
    with pytest.raises(AppError) as error:
        _check_agent_endpoint('http://127.0.0.1:8765')
    assert 'AGENT_ENDPOINT_ALLOWLIST' in error.value.message


def test_startup_warns_once_without_inspecting_agents(monkeypatch, caplog):
    import asyncio
    import logging
    from app import main
    monkeypatch.setattr(main.settings, 'validate', lambda: None)
    monkeypatch.setattr(main.settings, 'run_worker', False)
    monkeypatch.setattr(main, 'get_pool', lambda: None)
    monkeypatch.setattr(main.payments, 'validate_payment_environment', lambda: None)   # sem banco
    monkeypatch.setattr(main, 'close_pool', lambda: None)
    monkeypatch.setattr(main, 'tx', lambda: pytest.fail('startup must not inspect agent records'))
    async def start():
        async with main.lifespan(main.app):
            pass
    with caplog.at_level(logging.WARNING, logger='locaplay'):
        asyncio.run(start())
    warnings = [r for r in caplog.records if 'AGENT_ENDPOINT_ALLOWLIST' in r.getMessage()]
    assert len(warnings) == 1
    assert '127.0.0.1' not in warnings[0].getMessage()


def dns(monkeypatch, *addresses):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: [
        (socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
        for ip in addresses])


@pytest.mark.parametrize('ip', ['0.0.0.0', '10.1.2.3', '172.16.0.1', '192.168.1.2',
    '127.0.0.2', '169.254.169.254', '100.127.255.254', '224.0.0.1',
    '::', '::1', 'fe80::1', 'fc00::1', 'ff02::1', '::ffff:8.8.8.8', '2002:0808:0808::1'])
def test_dns_special_and_mixed_answers_rejected(monkeypatch, ip):
    dns(monkeypatch, '8.8.8.8', ip)
    with pytest.raises(ValueError):
        net.validate_endpoint('https://public.example')


@pytest.mark.parametrize('url', ['file:///tmp/a', 'ftp://public.example', 'https://[oops',
    'https://host:99999', 'https://host:0', 'https://ho st', 'https://a\\@b',
    'https://127.1', 'https://0x7f.0.0.1', 'https://[fe80::1%25eth0]',
    'https://host?', 'https://host#', 'https://a..b', 'https://-a.example'])
def test_malformed_urls(url):
    with pytest.raises(ValueError):
        net.validate_endpoint(url)


def test_public_ipv4_ipv6_and_empty_config(monkeypatch):
    dns(monkeypatch, '8.8.8.8', '2606:4700:4700::1111')
    assert validate_https_endpoint('https://public.example/v1') == 'https://public.example/v1'
    _check_agent_endpoint('https://public.example')
    assert validate_https_endpoint('') == ''
    assert _check_agent_endpoint(None) is None


def test_agent_exception_exact_origin_and_network(monkeypatch):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', json.dumps({
        'http://127.0.0.1:8765': ['127.0.0.1/32'],
        'https://agent.example:443': ['10.0.0.1/32'],
    }))
    _check_agent_endpoint('http://127.0.0.1:8765')
    _check_agent_endpoint('https://agent.example')
    for url in ['http://127.0.0.1:8766', 'https://other.example', 'https://agent.example:444']:
        with pytest.raises(AppError):
            _check_agent_endpoint(url)
    with pytest.raises(AppError):
        validate_https_endpoint('https://agent.example')
    dns(monkeypatch, '10.0.0.2')
    with pytest.raises(AppError):
        _check_agent_endpoint('https://agent.example')


def test_metadata_cannot_be_allowlisted(monkeypatch):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', '{"https://169.254.169.254:443":["169.254.169.254/32"]}')
    with pytest.raises(AppError):
        _check_agent_endpoint('https://169.254.169.254')


def test_rebinding_rejected_at_connection(monkeypatch):
    dns(monkeypatch, '8.8.8.8')
    net.validate_endpoint('https://public.example')
    dns(monkeypatch, '127.0.0.1')
    with pytest.raises(httpcore.ConnectError):
        net._Backend('public.example', 443, []).connect_tcp('public.example', 443)


class Stream:
    def __init__(self):
        self.incoming = b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}'
        self.sent = b''
        self.sni = None

    def read(self, max_bytes, timeout=None):
        result, self.incoming = self.incoming[:max_bytes], self.incoming[max_bytes:]
        return result

    def write(self, data, timeout=None):
        self.sent += data

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.sni = server_hostname
        return self

    def get_extra_info(self, info):
        return None

    def close(self):
        pass


def test_effective_connection_pins_ip_preserves_host_and_tls(monkeypatch):
    dns(monkeypatch, '8.8.8.8')
    stream, connections = Stream(), []
    def connect(self, host, port, **kwargs):
        connections.append((host, port))
        return stream
    monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp', connect)
    assert net.request('POST', 'https://public.example/v1', json={}).json() == {}
    assert connections == [('8.8.8.8', 443)]
    assert stream.sni == 'public.example'
    assert b'Host: public.example\r\n' in stream.sent


def test_dual_stack_fallback_uses_only_validated_ips(monkeypatch):
    dns(monkeypatch, '2606:4700:4700::1111', '8.8.8.8')
    seen = []
    def connect(self, host, port, **kwargs):
        seen.append(host)
        if ':' in host:
            raise httpcore.ConnectError('IPv6 indisponivel neste host')
        return Stream()
    monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp', connect)
    assert net.get('https://public.example').json() == {}
    assert seen == ['2606:4700:4700::1111', '8.8.8.8']


@pytest.mark.parametrize('location', ['http://169.254.169.254/', 'https://[::1]/', 'https://other.example'])
def test_redirects_never_followed(monkeypatch, location):
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(302, headers={'location': location})
    monkeypatch.setattr(net, '_Transport', lambda *a: httpx.MockTransport(respond))
    with pytest.raises(httpx.HTTPStatusError):
        net.get('https://public.example')
    assert len(calls) == 1


def test_response_limit(monkeypatch):
    monkeypatch.setattr(net, 'MAX_RESPONSE_BYTES', 16)
    monkeypatch.setattr(net, '_Transport', lambda *a: httpx.MockTransport(
        lambda request: httpx.Response(200, content=b'x' * 17)))
    with pytest.raises(httpx.ReadError):
        net.get('https://public.example')


def test_dns_empty_failure_timeout_and_saturation(monkeypatch):
    dns(monkeypatch)
    with pytest.raises(ValueError):
        net.validate_endpoint('https://public.example')

    def failed(*a, **kw):
        raise socket.gaierror()
    monkeypatch.setattr(socket, 'getaddrinfo', failed)
    with pytest.raises(ValueError):
        net.validate_endpoint('https://public.example')
    class Future:
        def add_done_callback(self, cb):
            cb(self)
        def result(self, timeout):
            assert timeout == net.DNS_TIMEOUT
            raise TimeoutError()
        def cancel(self):
            pass
    monkeypatch.setattr(net._resolver, 'submit', lambda *a: Future())
    with pytest.raises(ValueError):
        net.validate_endpoint('https://public.example')
    monkeypatch.setattr(net._dns_slots, 'acquire', lambda **kw: False)
    with pytest.raises(ValueError):
        net.validate_endpoint('https://public.example')


def test_blocked_dns_has_bounded_calls_and_does_not_hold_process_open():
    backend = str(Path(__file__).resolve().parents[1])
    code = f'''
import sys, socket, threading, time
sys.path.insert(0, {backend!r})
from app.core import endpoint_http as net
entered = []
blocked = threading.Event()
def stalled(*args):
    entered.append(1)
    blocked.wait()
socket.getaddrinfo = stalled
started = time.monotonic()
for _ in range(5):
    try:
        net._resolve('blocked.example', 443, [], timeout=0.02)
    except ValueError:
        pass
    else:
        raise AssertionError('unresolved DNS accepted')
assert len(entered) == 4, entered
assert time.monotonic() - started < 0.5
print('bounded DNS timeout; interpreter must exit', flush=True)
'''
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code],
                            capture_output=True, text=True, timeout=2, check=True)
    assert 'bounded DNS timeout' in result.stdout


def test_unsolicited_compression_rejected_before_decoding(monkeypatch):
    class Compressed(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail('compressed content must not be consumed')
    def respond(request):
        assert request.headers['accept-encoding'] == 'identity'
        return httpx.Response(200, headers={'content-encoding': 'gzip'}, stream=Compressed())
    monkeypatch.setattr(net, '_Transport', lambda *a: httpx.MockTransport(respond))
    with pytest.raises(httpx.ReadError):
        net.get('https://public.example')


def test_deadline_caps_each_read_and_tls(monkeypatch):
    stream = Stream()
    wrapper = net._DeadlineStream(stream, 10)
    monkeypatch.setattr(net.time, 'monotonic', lambda: 8)
    assert wrapper._timeout(50) == 2
    assert wrapper.start_tls(None, server_hostname='public.example').deadline == 10
    assert stream.sni == 'public.example'
    monkeypatch.setattr(net.time, 'monotonic', lambda: 11)
    with pytest.raises(httpcore.ReadTimeout):
        wrapper.read(10, timeout=50)


@pytest.mark.parametrize('value', ['*', '[]', '{"https://agent.example:443":"*"}',
    '{"https://agent.example:443":["not-a-network"]}'])
def test_malformed_exception_fails_closed(monkeypatch, value):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', value)
    with pytest.raises(AppError):
        _check_agent_endpoint('https://agent.example')


def test_private_connection_only_with_exact_exception(monkeypatch):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', '{"https://agent.example:443":["10.0.0.1/32"]}')
    seen = []
    monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp',
        lambda self, host, port, **kw: seen.append((host, port)) or Stream())
    assert net.get('https://agent.example').json() == {}
    assert seen == [('10.0.0.1', 443)]
    with pytest.raises(httpx.ConnectError):
        net.request('POST', 'https://agent.example')


@pytest.mark.parametrize('consumer', ['ai', 'agent', 'discovery', 'psn'])
def test_consumers_use_guarded_http(monkeypatch, consumer):
    from app.services import ai_chat, ps5_discovery
    from app.routers import psn_accounts
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    from app.gamebridge.contract import ConsoleRef
    seen = []
    def transport(*args):
        seen.append(args[:2])
        return httpx.MockTransport(lambda request: httpx.Response(200, json={
            'ok': True, 'choices': [{'message': {'content': 'ok'}}]}))
    monkeypatch.setattr(net, '_Transport', transport)
    if consumer == 'ai':
        assert ai_chat._call_provider({'provider': 'openai', 'model': 'test', 'endpoint': ''},
                                      'synthetic', 'system', []) == 'ok'
        assert seen == [('api.openai.com', 443)]
    elif consumer == 'agent':
        ref = ConsoleRef('test', 'PS4', 'remote_play_direct',
                         agent_endpoint='https://agent.example', agent_token='synthetic', settings={})
        assert DirectRemotePlayAdapter()._call(ref, 'health')['ok'] is True
    elif consumer == 'discovery':
        assert ps5_discovery._agent_request(('https://agent.example', 'synthetic'), '/devices')['ok'] is True
    else:
        assert psn_accounts._send_agent(('https://agent.example', 'synthetic'), '/devices')['ok'] is True
    assert seen
