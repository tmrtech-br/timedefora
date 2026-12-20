"""Card 422 (parte 2): teste de conexão direta antes do pagamento e devolução quando não conecta."""
from datetime import timedelta
from unittest.mock import Mock

import pytest

from app import turn
from app.config import settings
from app.core import timeutil
from app.core.db import all_, one, tx
from app.core.errors import conflict
from app.gamebridge import AdapterError
from app.services import direct_test, sessions
from conftest import at, login, make_user, reserve
from test_turn import cloud  # noqa: F401 (fixture)
from test_console_reconnect import active

GB = 10**9


class FakeAgent:
    """Agente com a função de teste; `connected` simula o que ele observou no canal."""
    simulated = False
    def __init__(self):
        self.calls, self.connected, self.received, self.supported, self.down = [], False, None, True, False

    def direct_probe_supported(self, ref):
        return self.supported

    def direct_probe(self, ref, action, payload):
        self.calls.append((action, payload))
        if self.down:
            raise AdapterError('agent_unavailable', 'fora do ar')
        if action == 'offer':
            return {'sdp': 'resposta-do-agente'}
        return {'connected': self.connected, 'received': self.received}


@pytest.fixture
def agent(monkeypatch, cloud):
    fake = FakeAgent()
    monkeypatch.setattr(direct_test, 'get_adapter', lambda method: fake)
    return fake


def stored(gb):
    with tx() as conn:
        conn.execute('insert into turn_usage(month, bytes) values (%s,%s) '
                     'on conflict (month) do update set bytes=excluded.bytes', ('2026-12-01', gb * GB))


def pending(world, freeze, name='comprador', minutes=30):
    freeze(at(2, 8))
    api = login(make_user(name))
    response = reserve(api, world, minutes)
    assert response.status_code == 201 or response.status_code == 200, response.text
    return api, response.json()['id']


def checkout(api, rid, proof=None):
    body = {'method': 'pix'}
    if proof:
        body['direct_proof'] = proof
    return api.post(f'/reservations/{rid}/checkout', json=body)


def payments_of(rid):
    with tx() as conn:
        return all_(conn, 'select * from payments where reservation_id=%s', (rid,))


def marked(rid):
    with tx() as conn:
        return one(conn, 'select direct_only_sale from reservations where id=%s', (rid,))['direct_only_sale']


def prove(api, rid, agent):
    started = api.post(f'/reservations/{rid}/direct-test', json={'sdp': 'oferta-do-navegador'})
    assert started.status_code == 200, started.text
    body = started.json()
    agent.connected, agent.received = True, body['nonce']
    confirmed = api.post(f'/reservations/{rid}/direct-test/confirm', json={'probe': body['probe']})
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()['proof']


def test_sale_is_normal_while_the_budget_covers_it(world, freeze, agent):
    api, rid = pending(world, freeze)
    assert api.get(f'/reservations/{rid}/direct-test').json()['required'] is False
    assert checkout(api, rid).status_code == 200
    assert marked(rid) is False and agent.calls == []


def test_not_required_when_relay_is_off(world, freeze, agent, monkeypatch):
    api, rid = pending(world, freeze)
    stored(800)
    monkeypatch.setattr(settings, 'turn_enabled', False)
    assert checkout(api, rid).status_code == 200


def test_short_budget_requires_proof_before_any_payment(world, freeze, agent):
    api, rid = pending(world, freeze)
    stored(798)  # sobram 2 GB; 30 min pedem 3 GB
    info = api.get(f'/reservations/{rid}/direct-test').json()
    assert info['required'] is True
    assert all(server['urls'].startswith('stun:') for server in info['ice_servers'])
    response = checkout(api, rid)
    assert response.status_code == 409 and response.json()['code'] == 'direct_connection_required'
    assert payments_of(rid) == []
    assert checkout(api, rid, 'falso').status_code == 409
    proof = prove(api, rid, agent)
    assert checkout(api, rid, proof).status_code == 200
    assert marked(rid) is True
    assert agent.calls[0] == ('offer', {'probe_id': agent.calls[0][1]['probe_id'], 'sdp': 'oferta-do-navegador'})


def test_already_sold_sessions_count_against_the_budget(world, freeze, agent):
    first, sold = pending(world, freeze, 'primeiro')
    stored(795)  # sobram 5 GB: cabe uma venda de 30 min (3 GB)
    assert checkout(first, sold).status_code == 200
    with tx() as conn:
        conn.execute("update reservations set status='confirmed' where id=%s", (sold,))
    api, rid = pending(world, freeze, 'segundo')  # 3 GB vendidos + 3 GB > 5 GB
    assert api.get(f'/reservations/{rid}/direct-test').json()['required'] is True


def test_browser_word_does_not_count(world, freeze, agent):
    api, rid = pending(world, freeze)
    stored(800)
    body = api.post(f'/reservations/{rid}/direct-test', json={'sdp': 'x'}).json()
    path, payload = f'/reservations/{rid}/direct-test/confirm', {'probe': body['probe']}
    assert api.post(path, json=payload).status_code == 409
    agent.connected, agent.received = True, 'outro-codigo'
    assert api.post(path, json=payload).status_code == 409
    agent.received = body['nonce']
    freeze(at(2, 8, 2))
    assert api.post(path, json=payload).status_code == 409  # pedido de teste expirado


def test_proof_is_bound_to_reservation_ip_and_time(world, freeze, agent):
    api, rid = pending(world, freeze)
    stored(800)
    proof = prove(api, rid, agent)
    user = one_user(rid)
    with tx() as conn:
        assert direct_test.proof_valid(proof, rid, user, 'testclient')
        assert not direct_test.proof_valid(proof, rid, user, '203.0.113.9')
        assert not direct_test.proof_valid(proof, user, user, 'testclient')
        assert not direct_test.proof_valid(proof, rid, rid, 'testclient')
    freeze(at(2, 8, 11))
    assert not direct_test.proof_valid(proof, rid, user, 'testclient')


def one_user(rid):
    with tx() as conn:
        return str(one(conn, 'select user_id from reservations where id=%s', (rid,))['user_id'])


@pytest.mark.parametrize('problem', ['old_agent', 'agent_down'])
def test_no_sale_when_the_agent_cannot_test(world, freeze, agent, problem):
    api, rid = pending(world, freeze)
    stored(800)
    agent.supported, agent.down = problem != 'old_agent', problem == 'agent_down'
    response = api.post(f'/reservations/{rid}/direct-test', json={'sdp': 'x'})
    assert response.status_code == 503 and response.json()['code'] == 'direct_test_unavailable'
    assert checkout(api, rid).status_code == 409 and payments_of(rid) == []


def test_other_customer_cannot_test_my_reservation(world, freeze, agent):
    api, rid = pending(world, freeze)
    stored(800)
    other = login(make_user('intruso'))
    assert other.post(f'/reservations/{rid}/direct-test', json={'sdp': 'x'}).status_code == 404
    assert other.get(f'/reservations/{rid}/direct-test').status_code == 404


def direct_session(world, freeze, mark=True):
    api, rid, sid = active(world, freeze)
    with tx() as conn:
        conn.execute('update game_sessions set direct_only_sale=%s where id=%s', (mark, sid))
    return api, rid, sid


def finish(sid, reason='time_up'):
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where id=%s', (sid,)), reason,
                             'expired' if reason == 'time_up' else 'ended')
        return one(conn, 'select end_reason from game_sessions where id=%s', (sid,))['end_reason']


def refunds_of(rid):
    with tx() as conn:
        return all_(conn, 'select * from refunds where reservation_id=%s', (rid,))


@pytest.mark.parametrize('reason', ['time_up', 'user_ended', 'no_show', 'failure'])
def test_direct_sale_that_never_showed_video_is_our_failure_and_refunded(world, freeze, cloud, reason):
    api, rid, sid = direct_session(world, freeze)
    assert finish(sid, reason) == 'failure'
    refunds = refunds_of(rid)
    assert [(r['amount_cents'], r['status']) for r in refunds] == [(5000, 'completed')]
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'completed'


def test_direct_sale_with_video_is_charged_normally(world, freeze, cloud):
    api, rid, sid = direct_session(world, freeze)
    response = api.post(f'/sessions/{sid}/video-ready', json={'video_generation': 0},
                        headers={'X-Input-Token': api.input_token})
    assert response.status_code == 200, response.text
    assert finish(sid) == 'time_up'
    assert refunds_of(rid) == []


def test_normal_sale_keeps_the_old_rule(world, freeze, cloud):
    api, rid, sid = direct_session(world, freeze, mark=False)
    assert finish(sid) == 'time_up'
    assert refunds_of(rid) == []


def test_customer_who_never_opened_the_session_is_still_no_show(world, freeze, cloud):
    api, rid, sid = direct_session(world, freeze)
    with tx() as conn:
        conn.execute("delete from session_events where session_id=%s and event_type='joined'", (sid,))
    assert finish(sid, 'no_show') == 'no_show'
    assert refunds_of(rid) == []


def test_session_inherits_the_direct_only_mark(world, freeze, agent):
    api, rid = pending(world, freeze)
    stored(800)
    assert checkout(api, rid, prove(api, rid, agent)).status_code == 200
    payment = payments_of(rid)[0]['id']
    assert api.post(f'/payments/simulated/{payment}/notify', json={'outcome': 'approved'}).status_code == 200
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    with tx() as conn:
        assert one(conn, 'select direct_only_sale from game_sessions where reservation_id=%s', (rid,))['direct_only_sale']


def test_video_notice_with_wrong_generation_does_not_block_the_refund(world, freeze, cloud):
    api, rid, sid = direct_session(world, freeze)
    response = api.post(f'/sessions/{sid}/video-ready', json={'video_generation': 99},
                        headers={'X-Input-Token': api.input_token})
    assert response.status_code == 200, response.text
    assert finish(sid) == 'failure'
    assert len(refunds_of(rid)) == 1


def waiting_session(world, freeze, agent):
    """Venda direta paga, sessão liberada pelo worker (console real) e jogador ainda fora."""
    api, rid = pending(world, freeze)
    stored(800)
    assert checkout(api, rid, prove(api, rid, agent)).status_code == 200
    payment = payments_of(rid)[0]['id']
    assert api.post(f'/payments/simulated/{payment}/notify', json={'outcome': 'approved'}).status_code == 200
    with tx() as conn:
        sid = sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (rid,)))['id']
        conn.execute("update game_sessions set adapter_method='remote_play_native' where id=%s", (sid,))
    return api, rid, sid


def refuse_entry(monkeypatch):
    def busy(conn, r):
        raise conflict('console_busy', 'O console ainda está em uso.')
    monkeypatch.setattr(sessions, 'prepare_session', busy)


def test_customer_who_tried_and_never_got_in_is_refunded(world, freeze, agent, monkeypatch):
    api, rid, sid = waiting_session(world, freeze, agent)
    refuse_entry(monkeypatch)
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 409
    assert finish(sid, 'no_show') == 'failure'
    assert [r['amount_cents'] for r in refunds_of(rid)] == [5000]


def test_customer_who_never_tried_is_not_refunded(world, freeze, agent):
    api, rid, sid = waiting_session(world, freeze, agent)
    assert finish(sid, 'no_show') == 'no_show'
    assert refunds_of(rid) == []


def test_attempt_by_someone_else_or_outside_the_paid_time_does_not_count(world, freeze, agent, monkeypatch):
    api, rid, sid = waiting_session(world, freeze, agent)
    refuse_entry(monkeypatch)
    other = login(make_user('intruso'))
    assert other.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code >= 400
    freeze(at(2, 7, 50))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code >= 400
    freeze(at(2, 9))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code >= 400
    assert finish(sid, 'no_show') == 'no_show'
    assert refunds_of(rid) == []
