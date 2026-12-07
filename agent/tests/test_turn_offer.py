"""TURN por conexão; sem rede, captura ou console físico."""
import unittest
import asyncio
import logging
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from consoleagent.webrtc import connection_ice_servers
from consoleagent.webrtc import WebRtcHub, _private_turn_transport
from painel.logs import redact


class TurnOfferTests(unittest.TestCase):
    def test_offer_overrides_only_this_connection(self):
        fallback = [{'urls': 'stun:example.invalid'}]
        ephemeral = [{'urls': ['turn:example.invalid:3478', 'turns:example.invalid:443'],
                      'username': 'fake-user', 'credential': 'fake-password'}]
        self.assertEqual(connection_ice_servers({'ice_servers': ephemeral}, fallback), ephemeral)
        self.assertEqual(connection_ice_servers({}, fallback), fallback)
        self.assertEqual(fallback, [{'urls': 'stun:example.invalid'}])

    def test_invalid_offer_falls_back(self):
        fallback = [{'urls': 'stun:example.invalid'}]
        for value in (None, [], 'bad', [{'urls': 'https://example.invalid'}],
                      [{'urls': 'turn:example.invalid'}]):
            self.assertEqual(connection_ice_servers({'ice_servers': value}, fallback), fallback)

    def test_log_mask(self):
        text = redact('{"username":"fake-user","credential":"fake-password"}')
        self.assertNotIn('fake-user', text)
        self.assertNotIn('fake-password', text)

    def test_peer_receives_offer_servers_without_mutating_hub(self):
        fallback = [{'urls': 'stun:example.invalid'}]
        ephemeral = [{'urls': 'turns:example.invalid:443', 'username': 'fake-user', 'credential': 'fake-password'}]
        for offer in ({}, {'ice_servers': ephemeral}):
            hub = WebRtcHub(ice_servers=fallback)
            fake = SimpleNamespace(RTCIceServer=Mock(side_effect=lambda **k: k),
                RTCConfiguration=Mock(side_effect=lambda **k: k),
                RTCPeerConnection=Mock(side_effect=RuntimeError('stop before media')), RTCSessionDescription=Mock())
            with patch.dict(sys.modules, {'aiortc': fake}), patch('consoleagent.webrtc._require'):
                with self.assertRaisesRegex(RuntimeError, 'stop before media'):
                    asyncio.run(hub._answer('console', 'session', offer, None))
            received = fake.RTCConfiguration.call_args.kwargs['iceServers']
            self.assertEqual(received[0]['urls'], (ephemeral if offer else fallback)[0]['urls'])
            self.assertEqual(hub.ice, fallback)

    def test_library_logs_are_private_for_turn_tasks(self):
        @_private_turn_transport
        async def operation(_self, _console, _session, _offer):
            logging.getLogger('aioice.turn').warning('fake-user fake-password')
        with self.assertLogs('aioice.turn', level='WARNING') as captured:
            asyncio.run(operation(None, 'console', 'session', {'ice_servers': [{}]}))
        self.assertNotIn('fake-user', str(captured.output))
        self.assertNotIn('fake-password', str(captured.output))
