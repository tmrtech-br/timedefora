"""Two-phase negotiation/renewal with mocked agent; no socket or production DB."""
from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.services import spectator_transport
from app.services.spectators import Denied


class Transport(unittest.TestCase):
    def test_player_join_and_tick_never_flush_network_outbox(self):
        import ast
        root=Path(__file__).resolve().parents[1]/'backend/app'
        for file,function in [('services/sessions.py','join'),('worker.py','tick')]:
            tree=ast.parse((root/file).read_text(encoding='utf-8'))
            fn=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name==function)
            self.assertFalse(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and
                n.func.id=='flush_revocations' for n in ast.walk(fn)),file)

    def test_outbox_budget_stops_new_network_attempts_and_releases_db_locks(self):
        active,clock=[False],[0.]
        conn=Mock()
        conn.execute.return_value.fetchone.return_value={
            'grant_id':'peer','console_id':'console','session_id':'session','attempts':1}
        @contextmanager
        def transaction():
            active[0]=True
            try: yield conn
            finally: active[0]=False
        adapter=Mock()
        def network(*args,**kwargs):
            self.assertFalse(active[0])
            self.assertGreater(kwargs['timeout'],0)
            self.assertLessEqual(kwargs['timeout'],.25)
            clock[0]+=1
            return {}
        adapter.spectator_call.side_effect=network
        with patch('app.services.spectators.REVIEW_APPROVED',True), \
             patch('app.core.db.tx',transaction), \
             patch('app.services.consoles.console_ref',return_value=SimpleNamespace(method='synthetic')), \
             patch('app.gamebridge.get_adapter',return_value=adapter), \
             patch.object(spectator_transport,'time',SimpleNamespace(monotonic=lambda:clock[0])):
            self.assertEqual(spectator_transport.flush_revocations(),1)
        self.assertEqual(adapter.spectator_call.call_count,1)

    def test_revocation_consumer_lifecycle_is_separate_from_tick(self):
        from app.worker import WorkerThread
        with patch('app.worker.DiagnosticWorker'),patch('app.worker.ConsoleStatusWorker'), \
             patch.object(spectator_transport,'RevocationWorker') as consumer:
            worker=WorkerThread()
            with patch('app.worker.tick',side_effect=lambda:worker._stopping.set()) as tick:
                worker.run()
            tick.assert_called_once_with()
            consumer.return_value.start.assert_called_once_with()
            consumer.return_value.request_stop.assert_called_once_with()
            consumer.return_value.join.assert_called_once_with(timeout=1)

    def test_closed_review_gate_keeps_revocation_thread_idle(self):
        with patch('app.services.spectators.REVIEW_APPROVED',False), \
             patch.object(spectator_transport,'flush_revocations',side_effect=AssertionError('Unexpected network')):
            spectator_transport.RevocationWorker().run()
    def test_revoked_during_offer_or_renew_closes_exact_peer_after_transaction(self):
        for operation in ('offer','renew'):
            with self.subTest(operation=operation):
                active=[False]
                @contextmanager
                def transaction():
                    active[0]=True
                    try: yield object()
                    finally: active[0]=False
                grant={'id':'peer','console_id':'console','session_id':'session','media_generation':2}
                adapter=Mock()
                def network(ref,action,payload):
                    self.assertFalse(active[0], 'Network must not hold DB locks')
                    self.assertEqual(payload['grant_id'],'peer')
                    if action in ('offer','renew'):
                        self.assertEqual(payload['lease_ms'],2000)
                        self.assertNotIn('lease_until',payload)
                    return {'answer':{'type':'answer','sdp':'synthetic'}}
                adapter.spectator_call.side_effect=network
                with patch('app.core.db.tx',transaction), \
                     patch('app.services.consoles.console_ref',return_value=SimpleNamespace(method='synthetic')), \
                     patch('app.gamebridge.get_adapter',return_value=adapter), \
                     patch.object(spectator_transport.authority,'validate',side_effect=[grant,Denied('revoked')]):
                    with self.assertRaises(Denied):
                        if operation=='offer': spectator_transport.offer('user','queue','fake-token',{'type':'offer','sdp':'synthetic'})
                        else: spectator_transport.renew('user','queue','fake-token')
                self.assertEqual([c.args[1] for c in adapter.spectator_call.call_args_list],[operation,'close'])

    def test_review_gate_does_not_dispatch_outbox(self):
        with patch('app.services.spectators.REVIEW_APPROVED',False), \
             patch('app.core.db.tx',side_effect=AssertionError('Unexpected DB access')):
            self.assertEqual(spectator_transport.flush_revocations(),0)


if __name__=='__main__': unittest.main()
