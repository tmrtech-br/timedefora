"""Offline: no DB, HTTP server, console, production imports or real media."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'agent'))
sys.path.insert(0, str(ROOT / 'backend'))

from app.services.spectators import Binding, SpectatorRegistry, Denied, effective_enabled, set_preference
from consoleagent.spectators import LatestFrames, validate_offer, SpectatorHub, SyntheticSource
from consoleagent.spectators import ExistingVideoSource
from consoleagent.screen_guard import SpectatorScreenGate
from types import SimpleNamespace


class Authorization(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.registry = SpectatorRegistry(clock=lambda: self.now)
        self.binding = Binding('user', 'queue', 'console', 'session', 1)

    def test_release_policy_requires_both_flags(self):
        from app.services.spectators import REVIEW_APPROVED
        self.assertEqual(effective_enabled(True,True,production=True),REVIEW_APPROVED)
        self.assertFalse(effective_enabled(False,True,production=False))
        self.assertFalse(effective_enabled(True,False,production=False))

    def test_repository_release_gates_match_owner(self):
        from app.services.spectators import REVIEW_APPROVED as backend_gate
        from consoleagent.spectators import REVIEW_APPROVED as agent_gate
        self.assertFalse(backend_gate)
        self.assertFalse(agent_gate)

    def test_no_consent_no_grant(self):
        with self.assertRaises(Denied):
            self.registry.issue(self.binding, eligible=True)

    def test_scope_expiry_and_no_resurrection(self):
        self.registry.consent('console', 'session', 1, True)
        token = self.registry.issue(self.binding, eligible=True)
        self.assertEqual(self.registry.validate(token, self.binding), self.binding)
        with self.assertRaises(Denied):
            self.registry.validate(token, Binding('other', 'queue', 'console', 'session', 1))
        self.now += 61
        with self.assertRaises(Denied):
            self.registry.validate(token, self.binding)

    def test_revoke_and_delayed_answer(self):
        self.registry.consent('console', 'session', 1, True)
        token = self.registry.issue(self.binding, eligible=True)
        self.registry.consent('console', 'session', 1, False)
        self.registry.consent('console', 'session', 1, True)
        with self.assertRaises(Denied):
            self.registry.validate(token, self.binding)

    def test_cap_rate_and_turn_revoke(self):
        self.registry.consent('console', 'session', 1, True)
        token = self.registry.issue(self.binding, eligible=True)
        with self.assertRaises(Denied):
            self.registry.issue(self.binding, eligible=True)
        self.registry.revoke_user('user')
        with self.assertRaises(Denied):
            self.registry.validate(token, self.binding)

    def test_queue_ineligible(self):
        self.registry.consent('console', 'session', 1, True)
        with self.assertRaises(Denied):
            self.registry.issue(self.binding, eligible=False)

    def test_only_owner_can_persist_preference(self):
        class Conn:
            def __init__(self): self.writes = []
            def execute(self, sql, args): self.writes.append((sql, args))
        conn = Conn()
        r = {'id': 'queue', 'user_id': 'player', 'console_id': 'console', 'status': 'confirmed'}
        with self.assertRaises(Denied):
            set_preference(conn, r, 'spectator', False)
        self.assertEqual(conn.writes, [])
        result = set_preference(conn, r, 'player', False)
        self.assertFalse(result['broadcast_allowed'])
        self.assertEqual(len(conn.writes), 2)
        self.assertTrue(all(row[1] == (False, 'queue') for row in conn.writes))

    def test_session_change_revokes_old_generation(self):
        self.registry.consent('console', 'session', 1, True)
        token = self.registry.issue(self.binding, eligible=True)
        self.registry.consent('console', 'next-session', 2, True)
        with self.assertRaises(Denied): self.registry.validate(token, self.binding)

    def test_concurrent_tabs_only_one_grant_and_optout_revokes(self):
        self.registry.consent('console', 'session', 1, True)
        def issue(_):
            try: return self.registry.issue(self.binding, eligible=True)
            except Denied: return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            tokens = [t for t in pool.map(issue, range(8)) if t is not None]
        self.assertEqual(len(tokens), 1)
        self.registry.consent('console', 'session', 1, False)
        with self.assertRaises(Denied): self.registry.validate(tokens[0], self.binding)

    def test_kill_switch_and_no_plaintext_token_retained(self):
        self.registry.consent('console', 'session', 1, True)
        token = self.registry.issue(self.binding, eligible=True)
        self.assertNotIn(token, repr(self.registry.__dict__))
        self.registry.stop()
        self.assertEqual(self.registry.metrics()['active'], 0)
        with self.assertRaises(Denied): self.registry.validate(token, self.binding)

    def test_offline_contract_owner_decision_and_live_gates(self):
        # Contract checks supplement domain tests; they don't prove SQL migration execution.
        migration = (ROOT / 'backend/migrations/099_spectator_preference.sql').read_text()
        self.assertEqual(migration.count('boolean not null default true'), 2)
        backend = (ROOT / 'backend/app/routers/play.py').read_text(encoding='utf-8')
        agent = (ROOT / 'agent/consoleagent/server.py').read_text(encoding='utf-8')
        self.assertIn("code=spectators.PRIVACY_BLOCK", backend)
        self.assertIn("if action.startswith('spectator/')", agent)


class Media(unittest.IsolatedAsyncioTestCase):
    async def test_existing_source_binds_runtime_and_unknown_revokes_without_grace(self):
        now = [10.]
        gate = SpectatorScreenGate(clock=lambda: now[0])
        frame = object()
        reads = []
        link = SimpleNamespace(raw_remote_play_video=True,video_frame=lambda: reads.append(1) or frame)
        runtime = SimpleNamespace(link=link,video_generation=2,session_id='s',
            cfg=SimpleNamespace(screen_guard_enabled=True),spectator_screen_gate=gate,
            media_allowed=lambda s,g: s=='s' and g==2,spectator_overlay_gate=gate,
            _target=SimpleNamespace(platform='PS5'))
        gate.observe('s',2,'JOGO_ESPERADO')
        source = ExistingVideoSource(runtime,'s')
        self.assertIs(source.frame(0),frame)
        self.assertEqual(len(reads),1)
        gate.observe('s',2,'DESCONHECIDA')
        self.assertFalse(source.allowed())
        with self.assertRaises(PermissionError): source.frame(1)
        gate.observe('s',2,'JOGO_ESPERADO')
        self.assertFalse(source.allowed())  # old source cannot resurrect
        new = ExistingVideoSource(runtime,'s')
        self.assertTrue(new.allowed())
        now[0] += 2
        self.assertFalse(new.allowed())  # stale sample denies

    async def test_transport_cut_blocks_already_buffered_rtp(self):
        from consoleagent.webrtc import guard_transport
        sent, allowed = [], [True]
        async def send(packet): sent.append(packet)
        transport=SimpleNamespace(_send_rtp=send)
        guard_transport(transport, lambda: allowed[0])
        await transport._send_rtp(b'synthetic')
        allowed[0]=False
        with self.assertRaises(ConnectionError): await transport._send_rtp(b'retransmission')
        self.assertEqual(sent,[b'synthetic'])

    async def test_live_source_and_unknown_cpu_denied(self):
        offer = {'type': 'offer', 'sdp': 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n'}
        hub = SpectatorHub(cpu=lambda: 0)
        with self.assertRaises(PermissionError):
            await hub.answer(('c', 's', 1, 'p'), offer, object(), lambda: True)
        hub = SpectatorHub()
        with self.assertRaises(PermissionError):
            await hub.answer(('c', 's', 1, 'p'), offer, SyntheticSource(), lambda: True)

    async def test_slow_consumer_bounded_and_independent(self):
        source = LatestFrames()
        fast, slow = source.subscribe(), source.subscribe()
        source.publish(1)
        self.assertEqual(await fast.get(), 1)
        source.publish(2)
        source.publish(3)
        self.assertEqual(slow.qsize(), 1)
        self.assertEqual(await slow.get(), 3)
        source.unsubscribe(slow)
        source.publish(4)
        self.assertEqual(await fast.get(), 4)
        self.assertEqual(source.metrics['subscribers'], 1)
        source.close()
        self.assertIsNone(await fast.get())

    async def test_control_sdp_rejected(self):
        good = {'type': 'offer', 'sdp': 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n'}
        validate_offer(good)
        for extra in ('m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n',
                      'a=sendrecv\r\n', 'm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n'):
            with self.assertRaises(ValueError):
                validate_offer({**good, 'sdp': good['sdp'] + extra})

    @unittest.skipUnless(importlib.util.find_spec('aiortc'), 'aiortc required for loopback')
    async def test_real_webrtc_generated_video_revoke_and_peer_isolation(self):
        from aiortc import RTCPeerConnection, RTCConfiguration
        import psutil
        if psutil.cpu_percent(interval=.2) > 70:
            self.skipTest('Host CPU above 70%')
        cpu = [0.]
        async def sample_cpu():
            while True:
                cpu[0] = psutil.cpu_percent(interval=None)
                await asyncio.sleep(.1)
        cpu_task = asyncio.create_task(sample_cpu())
        hub = SpectatorHub(cap=2, cpu=lambda: cpu[0])
        # aioice normally enumerates LAN interfaces. Confine every UDP socket to loopback.
        addresses = patch('aioice.ice.get_host_addresses', return_value=['127.0.0.1'])
        addresses.start()
        clients = []
        allowed = [True, True]
        frames = [asyncio.Event(), asyncio.Event()]
        async def connect(index):
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            clients.append(pc)
            pc.addTransceiver('video', direction='recvonly')
            @pc.on('track')
            def track(track):
                async def read():
                    try:
                        await track.recv()
                        frames[index].set()
                    except Exception: pass
                asyncio.create_task(read())
            await pc.setLocalDescription(await pc.createOffer())
            answer = await hub.answer(('console', 'session', 1, str(index)),
                {'type': 'offer', 'sdp': pc.localDescription.sdp}, SyntheticSource(),
                lambda: allowed[index])
            from aiortc import RTCSessionDescription
            await pc.setRemoteDescription(RTCSessionDescription(**answer))
            hub.renew(('console','session',1,str(index)),2)
        try:
            await connect(0)
            await connect(1)
            await asyncio.wait_for(asyncio.gather(*(e.wait() for e in frames)), 5)
            self.assertEqual(len(hub.sources), 1)
            self.assertEqual(len(hub.peers), 2)
            allowed[0] = False
            await asyncio.sleep(.15)
            self.assertEqual(len(hub.peers), 1)
            self.assertIn(('console', 'session', 1, '1'), hub.peers)
        finally:
            await hub.stop()
            await asyncio.gather(*(p.close() for p in clients))
            addresses.stop()
            cpu_task.cancel()
            await asyncio.gather(cpu_task, return_exceptions=True)
        self.assertFalse(hub.sources)


if __name__ == '__main__':
    unittest.main()
