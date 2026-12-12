"""Saída HTTP de endpoints configuráveis. Política aplicada novamente no connect."""
from concurrent.futures import Future, TimeoutError
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

import httpcore
import httpx

DNS_TIMEOUT = 3.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REQUEST_SECONDS = 65.0
_dns_slots = threading.BoundedSemaphore(4)


class _DaemonResolver:
    """No unbounded queue or interpreter-exit join of stalled OS resolvers.

    _resolve owns the four slots, including timed-out DNS calls until they end.
    A timeout cannot cancel getaddrinfo, so these bounded workers must be daemon
    threads rather than ThreadPoolExecutor workers registered for atexit joins.
    """

    def submit(self, function, *args):
        future = Future()

        def run():
            if not future.set_running_or_notify_cancel():
                return
            try:
                result = function(*args)
            except BaseException as error:
                future.set_exception(error)
            else:
                future.set_result(result)

        threading.Thread(target=run, name='endpoint-dns', daemon=True).start()
        return future


_resolver = _DaemonResolver()


def _lookup_dns(host, port):
    """Dedicated seam: endpoint DNS mocks must not affect database clients."""
    return socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)


def _invalid():
    return ValueError('Endpoint não autorizado pela política de saída.')


def _parse(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise _invalid()
    try:
        p = urlsplit(url)
        host = p.hostname
        port = p.port or (443 if p.scheme == 'https' else 80)
        if (p.scheme not in ('https', 'http') or not host or not 1 <= port <= 65535
                or p.username is not None or p.password is not None or '?' in url or '#' in url):
            raise _invalid()
        if '%' in host or host.endswith('.'):
            raise _invalid()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # Reject inet_aton legacy decimal/octal/hex and abbreviated IPv4.
            if re.fullmatch(r'(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*', host):
                raise _invalid()
            host = host.encode('idna').decode('ascii').lower()
            if len(host) > 253 or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                                      for label in host.split('.')):
                raise _invalid()
        return p, host, port
    except (ValueError, UnicodeError):
        raise _invalid() from None


def _networks(origin, agent):
    if not agent:
        return []
    try:
        entries = json.loads(os.getenv('AGENT_ENDPOINT_ALLOWLIST', '{}'))
        if not isinstance(entries, dict):
            raise _invalid()
        values = entries.get(origin, [])
        if not isinstance(values, list):
            raise _invalid()
        return [ipaddress.ip_network(v, strict=True) for v in values]
    except (ValueError, TypeError):
        raise _invalid() from None


def _allowed(address, networks):
    ip = ipaddress.ip_address(address)
    # IPv4-mapped and transition addresses cannot bypass the IPv4 policy.
    if isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.sixtofour or ip.teredo):
        return False
    if ip.is_multicast or ip.is_unspecified or ip.is_link_local:
        return False  # metadata/link-local never permitted, even by exception
    site_local = isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local
    return (ip.is_global and not ip.is_reserved and not site_local) or any(ip in n for n in networks)


def _resolve(host, port, networks, timeout=DNS_TIMEOUT):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not _dns_slots.acquire(blocking=False):
            raise _invalid()
        try:
            future = _resolver.submit(_lookup_dns, host, port)
        except Exception:
            _dns_slots.release()
            raise
        future.add_done_callback(lambda _: _dns_slots.release())
        try:
            results = future.result(timeout=timeout)
            addresses = list(dict.fromkeys(row[4][0] for row in results))
        except (OSError, TimeoutError):
            future.cancel()
            raise _invalid() from None
    else:
        addresses = [str(ip)]
    if not addresses or not all(_allowed(a, networks) for a in addresses):
        raise _invalid()
    return addresses


def validate_endpoint(url, *, agent=False, resolve=True):
    p, host, port = _parse(url)
    origin = f'{p.scheme}://{("[" + host + "]") if ":" in host else host}:{port}'
    networks = _networks(origin, agent)
    if p.scheme != 'https' and not networks:
        raise _invalid()
    if resolve:
        _resolve(host, port, networks)
    return host, port, networks


class _Backend(httpcore.SyncBackend):
    def __init__(self, host, port, networks, deadline=None):
        self.host, self.port, self.networks = host, port, networks
        self.deadline = deadline

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host != self.host or port != self.port:
            raise httpcore.ConnectError('Origem não autorizada.')
        started = time.monotonic()
        deadline = self.deadline or started + min(timeout or MAX_REQUEST_SECONDS, MAX_REQUEST_SECONDS)
        try:
            addresses = _resolve(host, port, self.networks, timeout=min(DNS_TIMEOUT, max(0, deadline - started)))
        except ValueError:
            raise httpcore.ConnectError('Destino não autorizado.') from None
        # Only the numeric IP reaches the socket backend; TLS SNI/certificate and
        # HTTP Host still use the original URL, maintained by httpcore.
        for index, address in enumerate(addresses):
            remaining = min(timeout or MAX_REQUEST_SECONDS, deadline - time.monotonic())
            if remaining <= 0:
                raise httpcore.ConnectTimeout('Tempo de conexão excedido.')
            try:
                stream = super().connect_tcp(address, port, timeout=remaining / (len(addresses) - index),
                                             local_address=local_address, socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                if index == len(addresses) - 1:
                    raise
            else:
                return _DeadlineStream(stream, deadline)


class _DeadlineStream:
    def __init__(self, stream, deadline):
        self.stream, self.deadline = stream, deadline

    def _timeout(self, timeout):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise httpcore.ReadTimeout('Tempo total excedido.')
        return min(timeout if timeout is not None else MAX_REQUEST_SECONDS, remaining)

    def read(self, max_bytes, timeout=None):
        return self.stream.read(max_bytes, timeout=self._timeout(timeout))

    def write(self, buffer, timeout=None):
        return self.stream.write(buffer, timeout=self._timeout(timeout))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _DeadlineStream(self.stream.start_tls(ssl_context, server_hostname=server_hostname,
                                                    timeout=self._timeout(timeout)), self.deadline)

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)

    def close(self):
        return self.stream.close()


class _Transport(httpx.HTTPTransport):
    def __init__(self, host, port, networks, deadline=None):
        # HTTPX's transport/pool adapter is private; regression tests cover it.
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl.create_default_context(), network_backend=_Backend(host, port, networks, deadline),
            max_connections=1, max_keepalive_connections=0, retries=0)


def request(method, url, *, agent=False, timeout=5.0, **kwargs):
    try:
        host, port, networks = validate_endpoint(url, agent=agent, resolve=False)
    except ValueError:
        raise httpx.ConnectError('Endpoint não autorizado.') from None
    limit = min(float(timeout), MAX_REQUEST_SECONDS)
    deadline = time.monotonic() + limit
    headers = httpx.Headers(kwargs.pop('headers', {}))
    headers['Accept-Encoding'] = 'identity'
    with httpx.Client(transport=_Transport(host, port, networks, deadline), trust_env=False,
                      follow_redirects=False, timeout=limit) as client:
        with client.stream(method, url, headers=headers, **kwargs) as response:
            if response.is_redirect:
                raise httpx.HTTPStatusError('Redirecionamento não autorizado.', request=response.request, response=response)
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                # Refuse unsolicited compression before decoding (zip bombs).
                raise httpx.ReadError('Compressão de resposta não autorizada.', request=response.request)
            content = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if time.monotonic() > deadline or len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise httpx.ReadError('Resposta excedeu os limites.', request=response.request)
                content.extend(chunk)
            headers = [(k, v) for k, v in response.headers.multi_items()
                       if k.lower() not in ('content-encoding', 'content-length', 'transfer-encoding')]
            return httpx.Response(response.status_code, headers=headers, content=bytes(content),
                                  request=response.request)


def get(url, **kwargs):
    return request('GET', url, agent=True, **kwargs)


def post(url, **kwargs):
    return request('POST', url, agent=True, **kwargs)
