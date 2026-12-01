"""Testes de consentimento e requisitos de conexão (M-003)."""
from conftest import at, login, make_user, pay, reserve

from app.core.db import all_, one, tx
from app.migrate import MIGRATIONS_DIR


def test_min_download_mbps_setting_and_legal_render():
    from conftest import Api

    api = Api()
    feat = api.get('/features')
    assert feat.status_code == 200, feat.text
    assert feat.json()['min_download_mbps'] == 50

    pol = api.get('/policies/cancellation')
    assert pol.status_code == 200, pol.text
    data = pol.json()
    assert data['version'] == '0.1-rascunho-conexao'
    assert data['requires_legal_review'] is True
    assert '## 9. Requisitos de conexão' in data['body']
    assert '50 Mbps' in data['body']
    assert 'O pagamento não é bloqueado por causa da conexão.' in data['body']
    assert '{min_download_mbps}' not in data['body']
    low = data['body'].lower()
    assert 'latência' not in low
    assert 'jitter' not in low
    assert 'perda de pacotes' not in low

    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('min_download_mbps', '75') on conflict (key) do update set value=excluded.value")

    assert api.get('/features').json()['min_download_mbps'] == 75
    assert '75 Mbps' in api.get('/policies/cancellation').json()['body']


def test_reservation_and_checkout_consent_records_version_date_and_null_result(world, freeze):
    u = make_user('netconsent')
    api = login(u)

    t_reserve = at(2, 5, 0)
    t_pay = at(2, 5, 1)
    t_retry = at(2, 5, 2)
    freeze(t_reserve)

    denied_res = api.post('/reservations', json={
        'game_id': str(world['game']['id']),
        'minutes': 10,
        'mode': 'queue',
        'accept_policy': False,
    })
    assert denied_res.status_code == 422, denied_res.text
    assert denied_res.json()['error']['code'] == 'policy_required'

    res = reserve(api, world, 10)
    assert res.status_code == 201, res.text
    rid = res.json()['id']

    with tx() as conn:
        acc_res = one(conn, """select a.accepted_at, a.connection_test_result, a.context, a.details, d.version
                               from policy_acceptances a join policy_documents d on d.id=a.policy_id
                               where a.reservation_id=%s and a.context='checkout'""", (rid,))
    assert acc_res is not None
    assert acc_res['version'] == '0.1-rascunho-conexao'
    assert acc_res['accepted_at'] == t_reserve
    assert acc_res['connection_test_result'] is None
    assert (acc_res['details'] or {}).get('stage') is None

    freeze(t_pay)
    denied_pay = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert denied_pay.status_code == 422, denied_pay.text
    assert denied_pay.json()['error']['code'] == 'policy_required'
    assert 'requisitos mínimos de conexão' in denied_pay.json()['error']['message']

    ok_pay = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'accept_policy': True})
    assert ok_pay.status_code == 200, ok_pay.text

    with tx() as conn:
        acc_pay = one(conn, """select a.accepted_at, a.connection_test_result, a.context, a.details, d.version
                               from policy_acceptances a join policy_documents d on d.id=a.policy_id
                               where a.reservation_id=%s and a.context='checkout'""", (rid,))
    assert acc_pay is not None
    assert acc_pay['version'] == '0.1-rascunho-conexao'
    assert acc_pay['accepted_at'] == t_reserve
    assert acc_pay['connection_test_result'] is None
    assert acc_pay['details']['stage'] == 'payment'
    assert acc_pay['details']['min_download_mbps'] == 50
    assert acc_pay['details']['payment_accepted_at'] == t_pay.isoformat()

    freeze(t_retry)
    retry_pay = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'accept_policy': True})
    assert retry_pay.status_code == 200, retry_pay.text

    with tx() as conn:
        acc_retry = one(conn, """select a.accepted_at, a.details
                                 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                                 where a.reservation_id=%s and a.context='checkout'""", (rid,))
    assert acc_retry is not None
    assert acc_retry['accepted_at'] == t_reserve
    assert acc_retry['details']['payment_accepted_at'] == t_pay.isoformat()


def test_legacy_reservation_keeps_old_acceptance_and_can_pay_after_consent(world):
    u = make_user('legadopay')
    api = login(u)
    res = reserve(api, world, 10)
    assert res.status_code == 201, res.text
    rid = res.json()['id']

    with tx() as conn:
        old_doc = one(conn, "select id from policy_documents where kind='cancellation' and version='0.1-rascunho'")
        assert old_doc is not None
        conn.execute(
            "update policy_acceptances set policy_id=%s, context='checkout' where reservation_id=%s",
            (old_doc['id'], rid),
        )

    detail = api.get(f'/reservations/{rid}')
    assert detail.status_code == 200, detail.text
    assert detail.json()['cancellation_policy']['version'] == '0.1-rascunho'

    denied = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert denied.status_code == 422, denied.text

    allowed = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix', 'accept_policy': True})
    assert allowed.status_code == 200, allowed.text

    with tx() as conn:
        rows = all_(conn, """select d.version, a.connection_test_result
                             from policy_acceptances a join policy_documents d on d.id=a.policy_id
                             where a.reservation_id=%s order by a.accepted_at""", (rid,))
    versions = [r['version'] for r in rows]
    assert '0.1-rascunho' in versions
    assert '0.1-rascunho-conexao' in versions
    assert all(r['connection_test_result'] is None for r in rows)


def test_migration_065_derives_from_prod_v1_and_is_idempotent():
    class _Rollback(Exception):
        pass

    sql_065 = (MIGRATIONS_DIR / '065_consentimento_conexao.sql').read_text(encoding='utf-8')
    v1_body = (
        '## 1. Como a reserva funciona\nTexto 1.\n\n'
        '## 2. Cancelamento pelo jogador\nInclui direito de arrependimento (art. 49 do CDC).\n\n'
        '## 3. Atraso e ausência\nTexto 3.\n\n'
        '## 4. Falha da plataforma ou do console\n'
        'Falha nossa gera compensação. Falhas da sua própria internet, navegador ou equipamento não geram reembolso; '
        'use o teste de conexão da sala de espera antes de começar.\n\n'
        '## 5. Manutenção\nTexto 5.\n\n'
        '## 6. Prazos e forma do reembolso\nTexto 6.\n\n'
        '## 7. Contestações\nTexto 7.\n\n'
        '## 8. Cupons\nTexto 8.'
    )

    try:
        with tx() as conn:
            conn.execute("update policy_documents set is_current=false where kind='cancellation'")
            conn.execute(
                """insert into policy_documents (kind, version, title, body, is_current, published_at, requires_legal_review)
                   values ('cancellation', '1.0', 'Política Oficial', %s, true, now(), false)""",
                (v1_body,),
            )

            conn.execute(sql_065)

            old_v1 = one(conn, "select is_current from policy_documents where kind='cancellation' and version='1.0'")
            assert old_v1 is not None and old_v1['is_current'] is False

            cur = one(conn, "select * from policy_documents where kind='cancellation' and is_current=true")
            assert cur is not None
            assert cur['version'] == '1.1'
            assert cur['title'] == 'Política Oficial'
            assert cur['requires_legal_review'] is True
            for sec in ('## 1.', '## 2.', '## 3.', '## 4.', '## 5.', '## 6.', '## 7.', '## 8.', '## 9. Requisitos de conexão'):
                assert sec in cur['body']
            assert 'art. 49 do CDC' in cur['body']
            assert 'Falhas da sua própria internet, navegador ou equipamento não geram reembolso' not in cur['body']
            assert 'Quando ficar comprovado que a falha decorreu exclusivamente da internet, do navegador ou do equipamento do próprio jogador, não há reembolso pelo período afetado.' in cur['body']
            assert 'O resultado de teste de conexão, sozinho, não comprova essa causa nem autoriza negar o pedido.' in cur['body']
            assert 'Sem comprovação, ou havendo dúvida, o pedido passa por análise humana.' in cur['body']
            assert 'Nada nesta cláusula limita os direitos previstos no Código de Defesa do Consumidor, inclusive o direito de arrependimento.' in cur['body']
            assert 'O pagamento não é bloqueado por causa da conexão.' in cur['body']
            assert '{min_download_mbps}' in cur['body']
            assert 'indenização' not in cur['body'].lower()

            # Reexecução deve ser idempotente: não cria nova versão nem repete a seção 9.
            conn.execute(sql_065)
            currents = all_(conn, "select version, body from policy_documents where kind='cancellation' and is_current=true")
            assert len(currents) == 1
            assert currents[0]['version'] == '1.1'
            assert currents[0]['body'].count('## 9. Requisitos de conexão') == 1
            assert one(conn, "select 1 from policy_documents where kind='cancellation' and version='1.1-conexao'") is None

            raise _Rollback()
    except _Rollback:
        pass


def test_refund_never_automatically_denied(world, freeze):
    u = make_user('estornook')
    api = login(u)

    # Mais de 2h antes do início (05:00 para janela das 08:00): estorno automático preservado.
    freeze(at(2, 5, 0))
    r1 = reserve(api, world, 10)
    assert r1.status_code == 201, r1.text
    id1 = r1.json()['id']
    assert pay(api, id1).status_code == 200
    c1 = api.post(f'/reservations/{id1}/cancel', json={'reason': 'Teste de cancelamento com antecedência'})
    assert c1.status_code == 200, c1.text
    assert c1.json()['status'] == 'cancelled'

    # Menos de 2h antes do início (07:00 para janela das 08:00): vai para análise humana, nunca negado automaticamente.
    freeze(at(2, 7, 0))
    r2 = reserve(api, world, 10)
    assert r2.status_code == 201, r2.text
    id2 = r2.json()['id']
    assert pay(api, id2).status_code == 200
    c2 = api.post(f'/reservations/{id2}/cancel', json={'reason': 'Instabilidade na conexão para análise'})
    assert c2.status_code == 200, c2.text
    assert c2.json()['status'] == 'requested'
