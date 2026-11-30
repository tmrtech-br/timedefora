from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.agent_audit import record


def test_audit_has_only_operational_context_and_poll_deduplication():
    writes = []
    class Conn:
        def execute(self, sql, args):
            writes.append((sql, args))
    record(Conn(), 'agent.prepare.requested', 'console_preparations', 'preparation',
           console_id='console', slug='game', reservation_id='12345678-abcd', once=True)
    sql, args = writes[0]
    assert 'not exists' in sql and args[4] is True
    assert 'actor_ip' not in sql and 'actor_user_id' not in sql
    assert args[3].obj == {'console_id': 'console', 'slug': 'game', 'reservation': '12345678', 'session': ''}
