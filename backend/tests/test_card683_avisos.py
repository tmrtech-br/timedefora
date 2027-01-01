"""Avisos de retenção e resultado usam somente categorias públicas."""
from app.core.db import all_, insert, one, tx
from app.services import notifications, owner_settlements, payments, streamer_commissions, streamer_review_notices, streamers
import pytest
from concurrent.futures import ThreadPoolExecutor
from conftest import make_user
from test_card499_streamers import _buy, _commission, _payment, _play, _setup


def test_sem_conta_avisos_de_retencao_e_rejeicao_sem_motivo_interno(world, freeze):
    admin, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        emails = all_(conn, "select * from notification_deliveries where event_code like 'streamer_review_%%'")
    assert len(emails) == 1 and emails[0]['user_id'] is None
    assert emails[0]['to_address'] == 'canal683@exemplo.com'
    assert emails[0]['payload']['prazo'] == '30 dias corridos'
    assert 'contestação' in emails[0]['payload']['motivo']
    assert notifications.process_deliveries(only_id=str(emails[0]['id']))['sent'] == 1
    with tx() as conn:
        message = one(conn, "select body_text from dev_mailbox where to_address='canal683@exemplo.com' order by id desc limit 1")
    assert '30 dias corridos' in message['body_text']
    secret = 'Dado interno que não deve sair'
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/reject", json={
        'reason': secret, 'expected_version': commission['version'], 'idempotency_key': 'reject-683'})
    assert response.status_code == 200, response.text
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        emails = all_(conn, "select * from notification_deliveries where event_code='streamer_review_rejected'")
    assert len(emails) == 1 and secret not in str(emails[0]['payload'])
    assert emails[0]['payload']['motivo'] == 'pagamento contestado ou estornado'


def test_conta_vinculada_recebe_portal_e_email_e_liberacao(world, freeze):
    admin, streamer = _setup(world, freeze)
    person = make_user('streamer683notice')
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com',user_id=%s,linked_at=now(),linked_via='invite' where id=%s",
                     (person['id'], streamer['id']))
        conn.execute('update notification_preferences set in_app_enabled=false where user_id=%s', (person['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    assert streamer_review_notices.run() == 1
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/release", json={
        'reason': 'Contestação resolvida', 'expected_version': commission['version'], 'idempotency_key': 'release-683'})
    assert response.status_code == 200, response.text
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        notices = all_(conn, "select event_code,body from notifications where user_id=%s and event_code like 'streamer_review_%%'", (person['id'],))
        emails = all_(conn, "select event_code from notification_deliveries where event_code like 'streamer_review_%%'")
    assert {n['event_code'] for n in notices} == {'streamer_review_held', 'streamer_review_released'}
    assert len(emails) == 2
    assert '30 dias corridos' in next(n['body'] for n in notices if n['event_code'] == 'streamer_review_held')


def test_categoria_desconhecida_nao_repete_texto_interno():
    assert streamer_review_notices._category('Nome ou dado interno') == 'análise pela equipe'
    assert streamer_review_notices._deadline({'original_basis': 'general', 'original_days': 10,
        'original_day_type': 'business', 'original_external_days': 30,
        'original_external_day_type': 'calendar'}) == '10 dias úteis (segunda a sexta, exceto feriados nacionais)'


def test_vinculo_posterior_retorna_aviso_ao_portal_sem_repetir_email(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    user = make_user('vinculo683')
    with tx() as conn:
        conn.execute("update streamers set user_id=%s,linked_at=now(),linked_via='invite' where id=%s", (user['id'], streamer['id']))
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_held'")['n'] == 1
        assert one(conn, "select count(*) n from notifications where event_code='streamer_review_held' and user_id=%s", (user['id'],))['n'] == 1


def test_falha_de_auditoria_reverte_fila(world, freeze, monkeypatch):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    def fail(*args, **kwargs):
        raise RuntimeError('auditoria indisponível')
    monkeypatch.setattr(streamer_review_notices, 'audit_event', fail)
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code like 'streamer_review_%%'")['n'] == 0


def test_cancelamento_de_comissao_retida_tem_resultado_proprio(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    with tx() as conn:
        conn.execute("update streamer_commissions set status='cancelled' where id=%s", (commission['id'],))
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_cancelled'")['n'] == 1
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_held'")['n'] == 0


def test_categorias_publicas_cobrem_todas_causas():
    assert set(streamer_review_notices._CATEGORIES) == set(streamer_commissions.CAUSE_MESSAGES)
    assert set(streamer_review_notices._RESULTS) == set(streamer_commissions.CAUSE_MESSAGES)
    assert streamer_review_notices._category('motivo interno', result=True) == streamer_review_notices._RESULT_GENERIC
    assert all('em análise' not in text for text in streamer_review_notices._RESULTS.values())


def test_sem_canal_ate_cadastrar_email(world, freeze):
    _, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        conn.execute("update streamers set email='novo683@exemplo.com' where id=%s", (streamer['id'],))
    assert streamer_review_notices.run() == 1


def test_usuario_excluido_nao_recebe_aviso(world, freeze):
    _, streamer = _setup(world, freeze)
    user = make_user('excluido683')
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com',user_id=%s,linked_at=now(),linked_via='invite' where id=%s", (user['id'], streamer['id']))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
        conn.execute("update users set status='deleted' where id=%s", (user['id'],))
    assert streamer_review_notices.run() == 0


def test_limpeza_lgpd_email_verificado_e_nao_verificado(world, freeze):
    _, streamer = _setup(world, freeze)
    email = 'canal683@exemplo.com'
    user = make_user('email683', email=email)
    with tx() as conn:
        conn.execute('update streamers set email=%s where id=%s', (email, streamer['id']))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        hold = one(conn, 'select h.id from streamer_review_holds h join streamer_commissions c on c.id=h.commission_id where c.reservation_id=%s', (rid,))
        def event_key():
            event = one(conn, "insert into streamer_review_history(hold_id,event,status) values (%s,'closed','eligible') returning id", (hold['id'],))
            return f"streamer_review:{event['id']}:email"
        insert(conn, 'notification_deliveries', {'channel': 'email', 'event_code': 'streamer_review_released',
               'template_code': 'streamer_review_released', 'dedupe_key': event_key(),
               'to_address': email.upper(), 'status': 'sent'})
        for state in ('failed', 'sending'):
            insert(conn, 'notification_deliveries', {'channel': 'email', 'event_code': 'streamer_review_rejected',
                   'template_code': 'streamer_review_rejected', 'dedupe_key': event_key(),
                   'to_address': email, 'status': state})
        conn.execute('update users set email_verified_at=null where id=%s', (user['id'],))
        streamers.release_account(conn, user['id'], email, email_verified=False)
        row = one(conn, "select * from notification_deliveries where event_code='streamer_review_held'")
        assert row['status'] == 'pending' and row['to_address'] == email
    with tx() as conn:
        conn.execute('update users set email_verified_at=now() where id=%s', (user['id'],))
        streamers.release_account(conn, user['id'], email.upper(), email_verified=True)
        row = one(conn, "select * from notification_deliveries where event_code='streamer_review_held'")
        assert row['status'] == 'skipped' and row['to_address'] is None and row['payload'] == {}
        sent = one(conn, "select * from notification_deliveries where event_code='streamer_review_released'")
        assert sent['status'] == 'sent' and sent['to_address'] is None and sent['payload'] == {}
        others = all_(conn, "select status,to_address,payload from notification_deliveries where event_code='streamer_review_rejected'")
        assert len(others) == 2 and all(x['status'] == 'skipped' and x['to_address'] is None and x['payload'] == {} for x in others)


def test_dois_workers_e_limite_de_lote(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: streamer_review_notices.run(limit=1), range(2))) == 1
    with tx() as conn:
        hold = one(conn, 'select h.id from streamer_review_holds h join streamer_commissions c on c.id=h.commission_id where c.reservation_id=%s', (rid,))
        conn.execute('update streamer_commissions set hold_reason=%s where reservation_id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['open_incident'], rid))
        conn.execute("insert into streamer_review_history(hold_id,event,status) values (%s,'closed','eligible')", (hold['id'],))
    assert streamer_review_notices.run(limit=1) == 1
    assert streamer_review_notices.run(limit=1) == 1
    assert streamer_review_notices.run(limit=1) == 0


def test_savepoint_permanece_proximo_aviso(world, freeze, monkeypatch):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
        hold = one(conn, 'select h.id from streamer_review_holds h join streamer_commissions c on c.id=h.commission_id where c.reservation_id=%s', (rid,))
        conn.execute("insert into streamer_review_history(hold_id,event,status) values (%s,'closed','eligible')", (hold['id'],))
    original = streamer_review_notices.audit_event
    calls = []
    def fail_first(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError('falha simulada')
        return original(*args, **kwargs)
    monkeypatch.setattr(streamer_review_notices, 'audit_event', fail_first)
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0


def test_tentativa_do_provedor_e_retentativa(world, freeze, monkeypatch):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        delivery = one(conn, "select id from notification_deliveries where event_code='streamer_review_held'")
    def fail(*args, **kwargs):
        raise RuntimeError('falha simulada')
    monkeypatch.setattr(notifications, 'send_email', fail)
    assert notifications.process_deliveries(only_id=str(delivery['id']))['failed'] == 1
    with tx() as conn:
        conn.execute('update notification_deliveries set next_attempt_at=%s where id=%s', (notifications.timeutil.now(), delivery['id']))
    monkeypatch.setattr(notifications, 'send_email', lambda *args, **kwargs: 'provider-683')
    assert notifications.process_deliveries(only_id=str(delivery['id']))['sent'] == 1
    assert streamer_review_notices.run() == 0


def test_rejeicao_com_conta_vinculada_e_causa_atual(world, freeze):
    admin, streamer = _setup(world, freeze)
    user = make_user('rejeicao683')
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com',user_id=%s,linked_at=now(),linked_via='invite' where id=%s", (user['id'], streamer['id']))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
        commission = one(conn, 'select * from streamer_commissions where reservation_id=%s', (rid,))
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['open_incident'], commission['id']))
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        delivery = one(conn, "select payload from notification_deliveries where event_code='streamer_review_held'")
        assert delivery['payload']['motivo'] == 'incidente técnico em análise'
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_released'")['n'] == 0
    commission = _commission(rid)
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/reject", json={
        'reason': 'Motivo interno confidencial', 'expected_version': commission['version'], 'idempotency_key': 'reject-683'})
    assert response.status_code == 200, response.text
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        notice = one(conn, "select body from notifications where user_id=%s and event_code='streamer_review_rejected'", (user['id'],))
    assert 'pagamento contestado ou estornado' in notice['body']
    assert 'Motivo interno confidencial' not in notice['body']


def test_streamer_travado_e_reprocessado_apos_liberacao(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    with tx() as conn:
        conn.execute('select id from streamers where id=%s for update', (streamer['id'],))
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(streamer_review_notices.run).result(timeout=10) == 0
    assert streamer_review_notices.run() == 1


def test_liberacao_parcial_com_outra_causa_nao_gera_resultado(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    assert streamer_review_notices.run() == 1
    monkeypatch.setattr(owner_settlements, '_uncovered_failed_refunds', lambda *args: ['00000000-0000-0000-0000-000000000001'])
    result = admin.post(f"/admin/streamers/commissions/{commission['id']}/release", json={
        'reason': 'Contestação resolvida', 'expected_version': commission['version'], 'idempotency_key': 'release-683'})
    assert result.status_code == 200 and result.json()['commission']['status'] == 'held', result.text
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_released'")['n'] == 0


def test_email_retido_nao_enviado_depois_do_fechamento(world, freeze, monkeypatch):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    commission = _commission(rid)
    with tx() as conn:
        delivery = one(conn, "select id from notification_deliveries where event_code='streamer_review_held'")
        conn.execute("update streamer_commissions set status='cancelled' where id=%s", (commission['id'],))
    def forbidden(*args, **kwargs):
        raise AssertionError('aviso de retenção não deve ser enviado')
    monkeypatch.setattr(notifications, 'send_email', forbidden)
    assert notifications.process_deliveries(only_id=str(delivery['id']))['sent'] == 0
    with tx() as conn:
        assert one(conn, 'select status from notification_deliveries where id=%s', (delivery['id'],))['status'] == 'skipped'


def test_mudanca_de_causa_notifica_motivo_atual(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        previous = one(conn, "select id from notification_deliveries where event_code='streamer_review_held'")
        conn.execute('update streamer_commissions set hold_reason=%s where reservation_id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['open_incident'], rid))
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    assert notifications.process_deliveries(only_id=str(previous['id']))['sent'] == 0
    with tx() as conn:
        assert one(conn, 'select status from notification_deliveries where id=%s', (previous['id'],))['status'] == 'skipped'
        rows = all_(conn, "select payload from notification_deliveries where event_code='streamer_review_held'")
    assert len(rows) == 2
    assert {row['payload']['motivo'] for row in rows} == {'contestação ou estorno do pagamento em análise', 'incidente técnico em análise'}


def test_mesma_categoria_nao_gera_novo_aviso(world, freeze):
    _, streamer = _setup(world, freeze)
    person = make_user('mesmacategoria683')
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com',user_id=%s,linked_at=now(),linked_via='invite' where id=%s", (person['id'], streamer['id']))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        original = one(conn, "select id from notification_deliveries where event_code='streamer_review_held'")
        conn.execute('update streamer_commissions set hold_reason=%s where reservation_id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['provider_reversal'], rid))
    assert streamer_review_notices.run() == 0
    assert streamer_review_notices.run() == 0
    assert notifications.process_deliveries(only_id=str(original['id']))['sent'] == 1
    with tx() as conn:
        assert one(conn, "select count(*) n from notifications where event_code='streamer_review_held' and hidden_by_user_at is null")['n'] == 1
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_held' and status='pending'")['n'] == 0


def test_usuario_bloqueado_nao_inverte_travas(world, freeze):
    _, streamer = _setup(world, freeze)
    user = make_user('lockuser683')
    with tx() as conn:
        conn.execute("update streamers set email='lock683@exemplo.com',user_id=%s,linked_at=now(),linked_via='invite' where id=%s", (user['id'], streamer['id']))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    with tx() as conn:
        conn.execute('select id from users where id=%s for update', (user['id'],))
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(streamer_review_notices.run).result(timeout=10) == 0
        conn.execute('select id from streamers where id=%s for update', (streamer['id'],))
    assert streamer_review_notices.run() == 1


def test_texto_generico_resultado_nao_repete_suporte():
    for code in ('streamer_review_rejected', 'streamer_review_cancelled'):
        template = notifications._template(None, code, 'in_app')
        reason = streamer_review_notices._RESULT_GENERIC if code.endswith('rejected') else 'análise pela equipe'
        body = notifications.render(template['body_text'], {'codigo': 'TDF', 'motivo': reason}, False)
        assert body.count('suporte') == 1
        if code.endswith('cancelled'):
            assert 'decisão da equipe' not in body


def test_exclusao_apaga_endereco_anterior_ao_vinculo_sem_apagar_terceiro(world, freeze):
    _, streamer = _setup(world, freeze)
    person = make_user('titular683', email='conta683@exemplo.com')
    with tx() as conn:
        conn.execute("update streamers set email='anterior683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        conn.execute("update streamers set user_id=%s,linked_at=now(),linked_via='invite',email='novo683@exemplo.com' where id=%s", (person['id'], streamer['id']))
        insert(conn, 'notification_deliveries', {'channel': 'email', 'event_code': 'streamer_review_held',
               'template_code': 'streamer_review_held', 'dedupe_key': 'streamer_review:00000000-0000-0000-0000-000000000001:email',
               'to_address': 'anterior683@exemplo.com'})
        streamers.release_account(conn, person['id'], person['email'], email_verified=True)
        rows = all_(conn, "select dedupe_key,to_address,status from notification_deliveries where event_code='streamer_review_held'")
    assert len(rows) == 2
    assert sum(row['to_address'] is None and row['status'] == 'skipped' for row in rows) == 1
    assert sum(row['to_address'] == 'anterior683@exemplo.com' and row['status'] == 'pending' for row in rows) == 1
