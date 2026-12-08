from datetime import timedelta

from psycopg.types.json import Jsonb

from app.core.db import all_, insert, one, tx

from conftest import login, make_user


def test_limpar_notificacoes_oculta_sem_apagar_e_registra_auditoria():
    player = make_user('notificado')
    other = make_user('outro_notificado')
    api, other_api = login(player), login(other)
    initial_count = len(api.get('/me/notifications').json())
    assert api.post('/me/notifications/read-all').status_code == 200

    def add(conn, user, suffix):
        return insert(conn, 'notifications', {'user_id': user['id'], 'event_code': 'test', 'title': 'Aviso',
                                              'body': 'Conteúdo preservado', 'dedupe_key': f'test:{suffix}'})

    with tx() as conn:
        first = add(conn, player, 'first')
        already_read = add(conn, player, 'read')
        other_message = add(conn, other, 'other')
    assert api.post(f"/me/notifications/{already_read['id']}/read").status_code == 200
    assert api.get('/me/session').json()['user']['unread_notifications'] == 1
    assert api.delete('/me/notifications').status_code == 204
    assert api.delete('/me/notifications').status_code == 204
    assert api.get('/me/notifications').json() == []
    assert api.get('/me/notifications?unread=true').json() == []
    assert api.get('/me/session').json()['user']['unread_notifications'] == 0
    assert str(other_message['id']) in [item['id'] for item in other_api.get('/me/notifications').json()]

    with tx() as conn:
        new = add(conn, player, 'new')
        saved = all_(conn, "select body from notifications where user_id=%s and event_code='test' and hidden_by_user_at is not null", (player['id'],))
        assert saved == [{'body': 'Conteúdo preservado'}] * 2
        events = all_(conn, "select details from audit_logs where action='notifications.cleared_by_user' and actor_user_id=%s", (player['id'],))
        assert events == [{'details': {'count': initial_count + 2}}]
        snapshot = one(conn, """select new_data->>'body' as body from audit_logs where table_name='notifications'
                                and record_id=%s and 'hidden_by_user_at' = any(changed_fields)""", (str(first['id']),))
        # Snapshots novos de auditoria não guardam texto livre (minimização LGPD, migração 093).
        assert snapshot == {'body': '[REDACTED]'}
    assert [item['id'] for item in api.get('/me/notifications?unread=true').json()] == [str(new['id'])]
    assert api.post('/me/notifications/read-all').status_code == 200
    assert api.get('/me/session').json()['user']['unread_notifications'] == 0


def _entrega(user, status, proximo, chave):
    with tx() as conn:
        return insert(conn, 'notification_deliveries', {
            'user_id': user['id'], 'channel': 'email', 'event_code': 'test', 'template_code': 'test',
            'dedupe_key': chave, 'to_address': 'a@exemplo.com', 'payload': Jsonb({}), 'status': status, 'attempts': 1,
            'next_attempt_at': proximo})


def _status(entrega_id):
    with tx() as conn:
        return one(conn, 'select status, attempts, last_error from notification_deliveries where id=%s', (entrega_id,))


def test_entrega_presa_em_sending_volta_a_ser_enviada_depois_do_prazo(monkeypatch):
    from app.core import timeutil
    from app.services import notifications
    monkeypatch.setattr(notifications, '_template', lambda conn, code, channel: {'subject': 's', 'body_text': 't', 'body_html': ''})
    enviados = []
    monkeypatch.setattr(notifications, 'send_email', lambda to, subject, text, html: enviados.append(to) or 'msg-1')
    user = make_user('preso_sending')
    agora = timeutil.now()
    vencida = _entrega(user, 'sending', agora - timedelta(minutes=1), 'aud31-vencida')
    em_andamento = _entrega(user, 'sending', agora + timedelta(minutes=4), 'aud31-andamento')
    assert notifications.process_deliveries() == {'sent': 1, 'failed': 0}
    assert _status(vencida['id'])['status'] == 'sent' and enviados == ['a@exemplo.com']
    assert _status(em_andamento['id'])['status'] == 'sending'          # reserva ainda válida: não duplica


def test_falha_inesperada_no_envio_marca_failed_e_nao_trava_o_lote(monkeypatch):
    from app.core import timeutil
    from app.services import notifications
    monkeypatch.setattr(notifications, '_template', lambda conn, code, channel: {'subject': 's', 'body_text': 't', 'body_html': ''})
    chamadas = []

    def envia(to, subject, text, html):
        chamadas.append(to)
        if len(chamadas) == 1:
            raise RuntimeError('falha do provedor')
        return 'msg-2'
    monkeypatch.setattr(notifications, 'send_email', envia)
    user = make_user('falha_inesperada')
    agora = timeutil.now()
    a = _entrega(user, 'pending', agora - timedelta(minutes=2), 'aud31-a')
    b = _entrega(user, 'pending', agora - timedelta(minutes=1), 'aud31-b')
    assert notifications.process_deliveries() == {'sent': 1, 'failed': 1}
    assert _status(a['id'])['status'] == 'failed' and 'falha do provedor' in _status(a['id'])['last_error']
    assert _status(b['id'])['status'] == 'sent'
