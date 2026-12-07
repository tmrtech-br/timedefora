"""Fluxo real do checkout e estorno; somente banco isolado da suíte."""
import pytest
from psycopg.types.json import Jsonb
from conftest import at, login, make_user, reserve
from app.core.db import all_, one, tx


def enable(value):
    with tx() as conn:
        conn.execute('''insert into global_settings(key,value) values (%s,%s)
                        on conflict(key) do update set value=excluded.value''',
                     ('checkout_connection_consent_enabled', Jsonb(value)))


def acceptances(rid):
    with tx() as conn:
        return all_(conn, 'select * from policy_acceptances where reservation_id=%s order by id', (rid,))


def test_flag_off_preserves_checkout(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    rid = reserve(api, world, 10).json()['id']
    before = acceptances(rid)
    assert api.get(f'/reservations/{rid}').json()['connection_policy'] is None
    assert api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 200
    assert acceptances(rid) == before


@pytest.mark.parametrize('network, result', [
    (None, 'nao_feito'), ({'status': 'poor'}, 'alto'),
    ({'status': 'good', 'download_mbps': 100, 'rtt_ms': 10, 'jitter_ms': 5}, 'ok'),
    ({'status': 'good', 'download_mbps': 100, 'rtt_ms': 101, 'jitter_ms': 5}, 'alto'),
    ({'status': 'inconclusive'}, 'inconclusivo'),
])
def test_enabled_acceptance_history_and_refund(world, freeze, network, result):
    freeze(at(2, 8))
    api = login(make_user())
    # A fixture padrão encerra a oferta às 10h; mantenha as 4h de antecedência para o estorno.
    with tx() as conn:
        conn.execute('update console_game_assignments set ends_at=%s where id=%s',
                     (at(2, 14), world['assignment']['id']))
    reservation = reserve(api, world, 10, mode='scheduled', start_at=at(2, 12))
    assert reservation.status_code == 201, reservation.text
    rid = reservation.json()['id']
    old = acceptances(rid)
    enable(True)
    detail = api.get(f'/reservations/{rid}').json()
    policy = detail['connection_policy']
    assert '50 Mbps' in policy['body'] and '100 ms' in policy['body'] and '30 ms' in policy['body']
    for consent in (None, {'accepted': True, 'version': 'antiga'}, {'accepted': False, 'version': policy['version']}):
        response = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'connection_consent': consent})
        assert response.status_code == 409
    assert acceptances(rid) == old
    consent = {'accepted': True, 'version': policy['version'], 'connection_test': network}
    checkout = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'connection_consent': consent})
    assert checkout.status_code == 200, checkout.text
    rows = acceptances(rid)
    assert all(row in rows for row in old)
    new = [row for row in rows if row['connection_evidence'] is not None]
    assert len(new) == 1
    evidence = new[0]['connection_evidence']
    assert evidence['result'] == result and evidence['version'] == policy['version']
    assert new[0]['accepted_at'] == at(2, 8) and new[0]['ip'] is None
    assert api.get(f'/reservations/{rid}').json()['cancellation_policy'] == detail['cancellation_policy']
    # Uma nova medição não altera o snapshot aceito.
    assert api.post(f'/reservations/{rid}/network-test', json={'status': 'poor'}).status_code == 200
    assert acceptances(rid) == rows
    pid = checkout.json()['payment_id']
    assert api.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'}).status_code == 200
    cancelled = api.post(f'/reservations/{rid}/cancel', json={'reason': 'Cancelamento dentro da antecedência'})
    assert cancelled.status_code == 200, cancelled.text
    with tx() as conn:
        refund = one(conn, 'select * from refunds where payment_id=%s', (pid,))
    assert refund is not None  # inclusive resultado alto, inconclusivo e não feito
