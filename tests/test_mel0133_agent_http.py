"""In-process HTTP only: no startup jobs, sockets, PSN or runtime creation."""
from pathlib import Path
import sys
import unittest
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent'))


class AgentHttp(unittest.TestCase):
    def test_relative_lease_wire_protocol_ignores_wall_clock_skew(self):
        from fastapi.testclient import TestClient
        from consoleagent.config import AgentConfig
        from consoleagent.server import create_app
        from unittest.mock import patch,AsyncMock,Mock
        from types import SimpleNamespace
        app=create_app(AgentConfig('unused','synthetic','synthetic'))
        client=TestClient(app)
        physical,sid,peer=str(uuid4()),str(uuid4()),str(uuid4())
        app.state.runtimes['console']=SimpleNamespace(session_id=sid,streaming=True)
        app.state.spectators.answer=AsyncMock(return_value={'type':'answer','sdp':'synthetic'})
        app.state.spectators.renew=Mock()
        body={'grant_id':peer,'session_id':sid,'generation':1,'lease_ms':2000,
              'offer':{'type':'offer','sdp':'synthetic'},'target':{'physical_device_id':physical}}
        headers={'Authorization':'Bearer synthetic'}
        with patch('consoleagent.spectators.REVIEW_APPROVED',True), \
             patch('consoleagent.spectators.ExistingVideoSource',return_value=object()), \
             patch('time.time',return_value=-10**12):
            response=client.post('/v1/spectators/console/offer',headers=headers,json=body)
            self.assertEqual(response.status_code,200)
            self.assertEqual(app.state.spectators.answer.call_args.kwargs['lease_seconds'],2)
            self.assertEqual(client.post('/v1/spectators/console/renew',headers=headers,json=body).status_code,200)
            for invalid in (0,2001,True,2.5):
                self.assertEqual(client.post('/v1/spectators/console/renew',headers=headers,
                                             json={**body,'lease_ms':invalid}).status_code,403)
    def test_authenticated_offer_and_renew_blocked_without_creating_runtime(self):
        from fastapi.testclient import TestClient
        from consoleagent.config import AgentConfig
        from consoleagent.server import create_app
        from unittest.mock import patch
        app=create_app(AgentConfig('unused','synthetic','synthetic'))
        client=TestClient(app)  # No context: startup/lease-renewal jobs intentionally not run.
        body={'grant_id':str(uuid4()),'session_id':str(uuid4()),'target':{'physical_device_id':str(uuid4())}}
        for action in ('offer','renew'):
            self.assertEqual(client.post(f'/v1/spectators/console/{action}',json=body).status_code,401)
            with patch('consoleagent.spectators.REVIEW_APPROVED',False):
                response=client.post(f'/v1/spectators/console/{action}',json=body,
                    headers={'Authorization':'Bearer synthetic'})
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['code'],'privacy_not_proven')
        self.assertFalse(app.state.runtimes)
        self.assertFalse(app.state.spectators.peers)
        self.assertEqual(client.post('/v1/spectators/console/close',json=body,
            headers={'Authorization':'Bearer synthetic'}).status_code,200)

    def test_revoke_action_cuts_spectator_before_runtime_work(self):
        from fastapi.testclient import TestClient
        from consoleagent.config import AgentConfig
        from consoleagent.server import create_app
        from unittest.mock import AsyncMock
        app=create_app(AgentConfig('unused','synthetic','synthetic'))
        physical,sid,peer=str(uuid4()),str(uuid4()),str(uuid4())
        binding=(physical,sid,1,peer)
        app.state.spectators.peers[binding]={}
        async def close(value): app.state.spectators.peers.pop(value)
        app.state.spectators.close=AsyncMock(side_effect=close)
        client=TestClient(app)
        response=client.post('/v1/consoles/console/input/revoke',headers={'Authorization':'Bearer synthetic'},
            json={'session_id':sid,'target':{'physical_device_id':physical}})
        self.assertEqual(response.status_code,200)
        app.state.spectators.close.assert_awaited_once_with(binding)
        self.assertFalse(app.state.runtimes)


if __name__=='__main__': unittest.main()
