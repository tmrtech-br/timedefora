"""In-process HTTP only: no startup jobs, sockets, PSN or runtime creation."""
from pathlib import Path
import sys
import unittest
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent'))


class AgentHttp(unittest.TestCase):
    def test_authenticated_offer_and_renew_blocked_without_creating_runtime(self):
        from fastapi.testclient import TestClient
        from consoleagent.config import AgentConfig
        from consoleagent.server import create_app
        app=create_app(AgentConfig('unused','synthetic','synthetic'))
        client=TestClient(app)  # No context: startup/lease-renewal jobs intentionally not run.
        body={'grant_id':str(uuid4()),'session_id':str(uuid4()),'target':{'physical_device_id':str(uuid4())}}
        for action in ('offer','renew'):
            self.assertEqual(client.post(f'/v1/spectators/console/{action}',json=body).status_code,401)
            response=client.post(f'/v1/spectators/console/{action}',json=body,
                headers={'Authorization':'Bearer synthetic'})
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['code'],'privacy_not_proven')
        self.assertFalse(app.state.runtimes)
        self.assertFalse(app.state.spectators.peers)
        self.assertEqual(client.post('/v1/spectators/console/close',json=body,
            headers={'Authorization':'Bearer synthetic'}).status_code,200)


if __name__=='__main__': unittest.main()
