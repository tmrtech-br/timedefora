"""Regressões offline: todos os sockets são dublês, sem rede/console."""
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent import discovery
from consoleagent.runtime import ConsoleRuntime, Job, System, Target

IP = '192.0.2.10'
MAC = 'aabbccddeeff'


def packet(host_id=MAC, host_type='PS4', title='CUSA00001'):
    headers = {'host-id': host_id, 'host-type': host_type, 'running-app-titleid': title}
    return ('HTTP/1.1 200 OK\n' + '\n'.join(f'{k}:{v}' for k, v in headers.items()
                                                   if v is not None)).encode()


class SocketDouble:
    def __init__(self, packets):
        self.packets = iter(packets)
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def bind(self, address):
        assert address == ('', 0)

    def setsockopt(self, *args):
        pass

    def settimeout(self, value):
        assert value > 0

    def sendto(self, data, address):
        self.sent.append(address)

    def recvfrom(self, size):
        try:
            return next(self.packets)
        except StopIteration:
            raise socket.timeout


class DiscoveryTests(unittest.TestCase):
    def discover(self, packets, **kwargs):
        sock = SocketDouble(packets)
        with patch.object(discovery.socket, 'socket', return_value=sock):
            result = discovery.discover(IP, attempts=1, **kwargs)
        self.assertTrue(sock.closed)
        self.assertEqual(sock.sent, [(IP, 987)])
        return result

    def test_unicast_ignores_another_ip_even_with_expected_id(self):
        result = self.discover([(packet(), ('192.0.2.99', 987)), (packet(), (IP, 987))])
        self.assertEqual([c.address for c in result], [IP])

    def test_strict_requires_registered_id_and_family(self):
        for host_id, host_type in [(None, 'PS4'), ('', 'PS4'), ('112233445566', 'PS4'),
                                   (MAC, None), (MAC, 'PS5')]:
            with self.subTest(host_id=host_id, host_type=host_type):
                self.assertEqual(self.discover([(packet(host_id, host_type), (IP, 987))],
                                               expected_host_id=MAC), [])

    def test_invalid_packet_does_not_prevent_later_valid_response(self):
        result = self.discover([(packet(None), (IP, 987)), (packet(), (IP, 987))],
                               expected_host_id='AA:BB:CC:DD:EE:FF')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].host_id, MAC)

    def test_legacy_without_registered_id_keeps_host_type_only(self):
        result = self.discover([(packet(None), (IP, 987))])
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0].host_id)

    def test_strict_without_unicast_never_opens_socket(self):
        with patch.object(discovery.socket, 'socket', side_effect=AssertionError('rede')):
            with self.assertRaises(ValueError):
                discovery.discover(None, expected_host_id=MAC)

    def test_legacy_hostname_validates_resolved_ip(self):
        sock = SocketDouble([(packet(), (IP, 987))])
        with patch.object(discovery.socket, 'socket', return_value=sock), \
                patch.object(discovery.socket, 'gethostbyname', return_value=IP):
            result = discovery.discover('console.test', attempts=1)
        self.assertEqual([c.address for c in result], [IP])

    def test_legacy_dns_failure_remains_an_empty_discovery(self):
        with patch.object(discovery.socket, 'gethostbyname', side_effect=socket.gaierror), \
                patch.object(discovery.socket, 'socket', side_effect=AssertionError('rede')):
            self.assertEqual(discovery.discover('console.test'), [])

    def test_ps5_strict_and_new_socket_for_each_read(self):
        sockets = [SocketDouble([(packet(host_type='PS5'), (IP, 9302))]) for _ in range(2)]
        with patch.object(discovery.socket, 'socket', side_effect=sockets):
            for _ in range(2):
                self.assertEqual(len(discovery.discover(IP, 'PS5', expected_host_id=MAC)), 1)
        self.assertTrue(all(s.closed and s.sent == [(IP, 9302)] * 2 for s in sockets))

    def test_legacy_broadcast_keeps_multiple_devices(self):
        sock = SocketDouble([(packet(), (IP, 987)), (packet('112233445566'), ('192.0.2.11', 987))])
        with patch.object(discovery.socket, 'socket', return_value=sock):
            result = discovery.discover(None)
        self.assertEqual(len(result), 2)

    def test_timeout_and_transport_error_return_no_console_and_close_socket(self):
        for error in (socket.timeout(), OSError('falha sintética')):
            sock = SocketDouble([])
            with patch.object(sock, 'recvfrom', side_effect=error), \
                    patch.object(discovery.socket, 'socket', return_value=sock):
                self.assertEqual(discovery.discover(IP, expected_host_id=MAC), [])
            self.assertTrue(sock.closed)

    def test_invalid_registered_id_never_opens_socket(self):
        with patch.object(discovery.socket, 'socket', side_effect=AssertionError('rede')):
            with self.assertRaises(ValueError):
                discovery.discover(IP, expected_host_id='invalid')


class SystemLegacyTests(unittest.TestCase):
    def target(self, **kwargs):
        return Target('c', 'lan', IP, 'PS4', 'Console', 'Console', local_host=IP, **kwargs)

    def info(self, host_id=MAC, title='CUSA00001', platform='PS4'):
        return discovery.parse_response(packet(host_id, platform, title), IP)

    def test_missing_title_or_timeout_keeps_legacy_empty_result(self):
        for platform in ('PS4', 'PS5'):
            for registered in ('', MAC):
                for observed in ([], [self.info(title=None, platform=platform)],
                                 [self.info(title='', platform=platform)]):
                    with self.subTest(platform=platform, registered=registered, observed=observed):
                        target = self.target(mac=registered)
                        target.platform = platform
                        incoming = iter([[self.info(platform=platform)], observed])
                        system = System(target, lambda *args: next(incoming))
                        self.assertEqual(system.running_app(), ('', ''))

    def test_panel_mac_does_not_enable_strict_identity_in_runtime(self):
        info = self.info(host_id='112233445566')
        system = System(self.target(mac=MAC), lambda *args: [info])
        self.assertEqual(system.host(), (IP, '112233445566'))
        self.assertEqual(system.running_app(), ('CUSA00001', ''))
        # A etapa 5 pode validar o host-id explicitamente; runtime segue legado.
        self.assertFalse(discovery.matches_identity(info, IP, MAC, 'PS4'))

    def test_cached_host_keeps_legacy_title_read(self):
        incoming = iter([[self.info()], [self.info(host_id='112233445566')]])
        system = System(self.target(mac=MAC), lambda *args: next(incoming))
        system.host()
        self.assertEqual(system.running_app(), ('CUSA00001', ''))

    def test_wake_keeps_legacy_even_when_panel_mac_differs(self):
        for registered in (MAC, ''):
            standby = self.info()
            standby.state = 'em repouso'
            standby.status_code = '620'
            incoming = iter([[standby], [self.info(host_id='112233445566')]])
            runtime = SimpleNamespace(d=SimpleNamespace(discover=lambda *args: next(incoming), wake=Mock()),
                                      cfg=SimpleNamespace(discovery_timeout_seconds=1, wake_timeout_seconds=10),
                                      link=SimpleNamespace(regist_key=lambda t: 'abcd'), _sleep=lambda _: None)
            self.assertEqual(ConsoleRuntime._wake(runtime, self.target(mac=registered), Job('connect', None)),
                             'Console acordado.')
            runtime.d.wake.assert_called_once()


if __name__ == '__main__':
    unittest.main()
