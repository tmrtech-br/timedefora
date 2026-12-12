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
        with patch('app.core.db.tx',side_effect=AssertionError('Unexpected DB access')):
            self.assertEqual(spectator_transport.flush_revocations(),0)


if __name__=='__main__': unittest.main()
