"""Avisos de retenção e resultado usam somente categorias públicas."""
from app.core.db import all_, one, tx
from app.services import notifications, payments, streamer_review_notices
import pytest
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
    assert emails[0]['payload']['motivo'] == 'contestação ou estorno do pagamento em análise'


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
    with pytest.raises(RuntimeError):
        streamer_review_notices.run()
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
    assert streamer_review_notices.run() == 2
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_cancelled'")['n'] == 1
