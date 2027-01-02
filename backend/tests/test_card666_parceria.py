"""Card 666: pausa, saída, encerramento e retenção por fraude com PostgreSQL."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, insert, one, tx
from app.core.errors import AppError
from app.services import notifications, streamer_commissions, streamer_fraud, streamer_partnership, streamers
from app.services import streamer_partnership_notices as notices

from conftest import admin_api, at, login, make_user, reserve
from test_card499_streamers import _buy, _commission, _play, _setup

REASON = 'Descumprimento das regras da parceria'


def _body(**extra):
    return {'reason': REASON, 'idempotency_key': str(uuid.uuid4()), **extra}


def _linked(streamer, name='streamer666'):
    user = make_user(name)
    with tx() as conn:
        conn.execute("update streamers set user_id=%s, linked_at=now(), linked_via='invite', email='canal666@exemplo.com' where id=%s",
                     (user['id'], streamer['id']))
    return login(user), user


def _status(streamer):
    with tx() as conn:
        return one(conn, 'select status from streamers where id=%s', (streamer['id'],))['status']


def _state(streamer, staff=False):
    with tx() as conn:
        return streamer_partnership.state(conn, streamer['id'], staff=staff)


@pytest.fixture(autouse=True)
def canal_de_aviso(monkeypatch):
    monkeypatch.setattr(notices, 'flags', lambda stored: (True, True))


def _email(streamer, status='sent', sent=True):
    with tx() as conn:
        streamer_partnership.mark_portal_notice(conn, streamer['id'])
        row = insert(conn, 'notification_deliveries', {
            'channel': 'email', 'event_code': 'streamer_retention', 'template_code': 'streamer_retention',
            'dedupe_key': f'teste666:{uuid.uuid4()}', 'to_address': 'canal666@exemplo.com', 'payload': Jsonb({}),
            'next_attempt_at': at(2, 9), 'status': status, 'sent_at': at(2, 9) if sent else None})
        streamer_partnership.attach_notice_email(conn, streamer['id'], row['id'])


def _post(api, streamer, action, **extra):
    return api.post(f"/admin/streamers/{streamer['id']}/partnership/{action}", json=_body(**extra))


def test_pausa_vale_na_hora_e_volta_sozinha_no_trigesimo_dia(world, freeze):
    admin, streamer = _setup(world, freeze)
    body = _body(note='prova interna 123')
    url = f"/admin/streamers/{streamer['id']}/partnership/pause"
    assert admin.post(url, json=body).status_code == 200
    assert admin.post(url, json=body).status_code == 200      # repetição não duplica
    assert _status(streamer) == 'paused'
    assert [e['event'] for e in _state(streamer)['history']] == ['paused']
    assert 'prova interna' not in str(_state(streamer))
    assert 'prova interna' in str(_state(streamer, staff=True))
    r = reserve(login(make_user('cliente_pausa')), world, 10, coupon_code='FULANA10')
    assert r.status_code == 422, r.text
    freeze(at(31, 9))
    streamer_partnership.run()
    assert _status(streamer) == 'paused'
    freeze(at(1, 12, month=1, year=2027))
    streamer_partnership.run()
    streamer_partnership.run()
    assert _status(streamer) == 'active'
    assert sorted(e['event'] for e in _state(streamer)['history']) == ['pause_expired', 'paused']


def test_admin_comum_nao_pausa_encerra_reativa_retem_nem_arquiva(world, freeze):
    _, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    admin, _ = admin_api('admin666', role='admin')
    assert _post(admin, streamer, 'pause').status_code == 403
    assert _post(admin, streamer, 'terminate').status_code == 403
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'status': 'paused'}).status_code == 403
    r = admin.post(f"/admin/streamers/{streamer['id']}/fraud-holds",
                   json={'reservation_id': str(rid), 'reason': REASON, 'idempotency_key': 'fraude-admin'})
    assert r.status_code == 403
    assert admin.delete(f"/admin/streamers/{streamer['id']}").status_code == 403
    assert _status(streamer) == 'active'


def test_motivo_e_obrigatorio(world, freeze):
    admin, streamer = _setup(world, freeze)
    r = admin.post(f"/admin/streamers/{streamer['id']}/partnership/pause", json={'idempotency_key': 'sem-motivo'})
    assert r.status_code == 422
    assert _status(streamer) == 'active'


def test_encerramento_pela_plataforma_so_conta_depois_que_o_email_sai(world, freeze):
    admin, streamer = _setup(world, freeze)
    assert _post(admin, streamer, 'terminate').status_code == 200
    _email(streamer, status='failed', sent=False)
    streamer_partnership.run()
    assert _state(streamer)['effective_date'] is None          # e-mail falhou: ainda não há data
    freeze(at(4, 10))
    with tx() as conn:                                         # reenvio: a data conta do envio que deu certo
        row = insert(conn, 'notification_deliveries', {
            'channel': 'email', 'event_code': 'streamer_retention', 'template_code': 'streamer_retention',
            'dedupe_key': 'teste666:reenvio', 'to_address': 'canal666@exemplo.com', 'payload': Jsonb({}),
            'next_attempt_at': at(4, 10), 'status': 'sent', 'sent_at': at(4, 10)})
        streamer_partnership.attach_notice_email(conn, streamer['id'], row['id'])
    streamer_partnership.run()
    assert _state(streamer)['effective_date'] == date(2026, 12, 15)
    assert _status(streamer) == 'active'


def test_saida_do_streamer_conta_do_pedido_e_pode_ser_cancelada_ate_o_ultimo_dia(world, freeze):
    _, streamer = _setup(world, freeze)
    person, user = _linked(streamer)
    freeze(at(2, 9))
    body = {'idempotency_key': 'saida-666-1'}
    assert person.post('/streamer/partnership/exit', json=body).status_code == 200
    assert person.post('/streamer/partnership/exit', json=body).status_code == 200
    assert _state(streamer)['effective_date'] == date(2026, 12, 11)
    freeze(at(11, 20))
    with tx() as conn:
        streamer_partnership.cancel_exit(conn, streamer['id'], actor=user['id'], key='cancela-666')
    assert _state(streamer)['state'] == 'active'


def test_fim_do_prazo_encerra_desativa_cupom_e_preserva_comissao(world, freeze):
    _, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _, user = _linked(streamer)
    freeze(at(2, 9))
    with tx() as conn:
        streamer_partnership.request_exit(conn, streamer['id'], actor=user['id'], key='saida-666-2')
    _email(streamer)
    streamer_partnership.run()
    freeze(at(11, 20))
    streamer_partnership.run()
    assert _status(streamer) == 'active'                       # último dia ainda vale
    freeze(at(12, 9))
    streamer_partnership.run()
    streamer_partnership.run()
    assert _status(streamer) == 'archived' and _state(streamer)['state'] == 'ended'
    with tx() as conn:
        assert not all_(conn, 'select 1 from coupons where streamer_id=%s and active', (streamer['id'],))
    assert (_commission(rid)['status'], _commission(rid)['amount_cents']) == ('eligible', 300)


def test_encerramento_a_partir_da_pausa_reativa_o_cupom_no_aviso_e_nao_cancela(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    assert _post(admin, streamer, 'terminate').status_code == 200
    assert _status(streamer) == 'paused'
    _email(streamer)
    streamer_partnership.run()
    assert _status(streamer) == 'active' and _state(streamer)['state'] == 'exit_scheduled'
    with pytest.raises(AppError, match='plataforma'), tx() as conn:
        streamer_partnership.cancel_exit(conn, streamer['id'], actor=user['id'], key='cancela-666-2')


def test_pausado_pede_saida_e_encerramento_imediato_e_do_superadmin(world, freeze):
    admin, streamer = _setup(world, freeze)
    person, _ = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    assert person.post('/streamer/partnership/exit', json={'idempotency_key': 'saida-666-3'}).status_code == 200
    assert _status(streamer) == 'paused'
    assert _post(admin, streamer, 'terminate', immediate=True).status_code == 200
    assert _status(streamer) == 'archived'


def test_pausas_simultaneas_registram_uma_so(world, freeze):
    _, streamer = _setup(world, freeze)
    actor = make_user('super666', roles=('client', 'superadmin'))['id']

    def pause(n):
        try:
            with tx(actor) as conn:
                streamer_partnership.pause(conn, streamer['id'], actor=actor, reason=REASON, note=None,
                                           key=f'pausa-simultanea-{n}')
            return True
        except AppError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(pause, range(2))) == [False, True]


def test_historico_nao_pode_ser_alterado(world, freeze):
    admin, streamer = _setup(world, freeze)
    assert _post(admin, streamer, 'pause').status_code == 200
    for sql in ('update streamer_partnership_events set public_reason=%s', 'delete from streamer_partnership_events'):
        with pytest.raises(psycopg.errors.CheckViolation), tx() as conn:
            conn.execute(sql, ('outro texto',) if '%s' in sql else None)


def test_conta_excluida_durante_a_pausa_nao_volta_sozinha(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    with tx() as conn:
        streamers.release_account(conn, user['id'], user['email'], email_verified=True)
    freeze(at(2, 9, month=1, year=2027))
    streamer_partnership.run()
    assert _status(streamer) == 'paused' and _state(streamer)['state'] == 'paused'


def test_pausa_continua_disponivel_com_saida_pendente(world, freeze):
    admin, streamer = _setup(world, freeze)
    person, _ = _linked(streamer)
    assert person.post('/streamer/partnership/exit', json={'idempotency_key': 'saida-666-4'}).status_code == 200
    assert _post(admin, streamer, 'pause').status_code == 200
    assert _status(streamer) == 'paused' and _state(streamer)['state'] == 'exit_scheduled'
    assert _post(admin, streamer, 'resume').status_code == 200
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'status': 'paused'}).status_code == 200
    assert _status(streamer) == 'paused' and _state(streamer)['state'] == 'exit_scheduled'


def test_superadmin_desiste_do_encerramento_mas_nao_da_saida_do_streamer(world, freeze):
    admin, streamer = _setup(world, freeze)
    assert _post(admin, streamer, 'terminate').status_code == 200
    assert _post(admin, streamer, 'pause').status_code == 200
    assert _post(admin, streamer, 'terminate/cancel').status_code == 200
    assert _status(streamer) == 'paused' and _state(streamer)['state'] == 'paused'
    assert _post(admin, streamer, 'terminate/cancel').status_code == 409


def test_pausa_feita_depois_do_pedido_nao_e_levantada_pelo_aviso(world, freeze):
    admin, streamer = _setup(world, freeze)
    assert _post(admin, streamer, 'terminate').status_code == 200
    assert _post(admin, streamer, 'pause').status_code == 200
    _email(streamer)
    streamer_partnership.run()
    assert _status(streamer) == 'paused' and _state(streamer)['state'] == 'exit_scheduled'


def test_pausa_nao_volta_sozinha_sem_recebimento_valido(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    assert _post(admin, streamer, 'pause').status_code == 200

    def refuse(*args, **kwargs):
        raise AppError(409, 'pix_required', 'sem recebimento')

    monkeypatch.setattr(streamers, '_require_receiving', refuse)
    freeze(at(2, 9, month=1, year=2027))
    streamer_partnership.run()
    streamer_partnership.run()
    assert _status(streamer) == 'paused'
    assert [e['event'] for e in _state(streamer)['history']].count('return_held') == 1


def test_motivo_da_exclusao_fica_so_com_a_equipe(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    r = admin.delete(f"/admin/streamers/{streamer['id']}", json={'reason': 'SEGREDO-INTERNO-666'})
    assert r.status_code == 200 and r.json()['archived'], r.text
    assert 'SEGREDO' not in str(_state(streamer))
    assert 'SEGREDO' in str(_state(streamer, staff=True))
    with tx() as conn:
        assert 'SEGREDO' not in str(streamers.export_data(conn, user['id']))


def test_saida_pelo_portal_fica_fechada_ate_existir_o_aviso(world, freeze, monkeypatch):
    _, streamer = _setup(world, freeze)
    person, _ = _linked(streamer)
    monkeypatch.setattr(notices, 'flags', lambda stored: (False, False))
    r = person.post('/streamer/partnership/exit', json={'idempotency_key': 'saida-666-5'})
    assert r.status_code == 409 and r.json()['code'] == 'exit_unavailable', r.text


def test_mesma_chave_com_outro_motivo_e_recusada_e_estado_exige_mfa(world, freeze):
    admin, streamer = _setup(world, freeze)
    url = f"/admin/streamers/{streamer['id']}/partnership/pause"
    body = _body()
    assert admin.post(url, json=body).status_code == 200
    assert admin.post(url, json={**body, 'reason': 'Outro motivo qualquer'}).status_code == 409
    common, _ = admin_api('admin666b', role='admin')
    assert common.get(f"/admin/streamers/{streamer['id']}/partnership").status_code == 403
    no_mfa = login(make_user('super_sem_mfa', roles=('client', 'superadmin')))
    assert no_mfa.get(f"/admin/streamers/{streamer['id']}/partnership").status_code == 403


def _hold(api, streamer, rid, key='fraude-666-1'):
    return api.post(f"/admin/streamers/{streamer['id']}/fraud-holds",
                    json={'reservation_id': str(rid), 'reason': 'Venda com cartão de terceiro', 'idempotency_key': key})


def _decision(api, hold, decision):
    return api.post(f"/admin/streamers/fraud-holds/{hold}/decision",
                    json={'decision': decision, 'reason': 'Análise concluída', 'idempotency_key': f'decide-{decision}'})


@pytest.mark.parametrize(('decision', 'final'), [('release', 'eligible'), ('confirm', 'rejected')])
def test_retencao_por_fraude_so_sai_por_decisao_do_superadmin(world, freeze, decision, final):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    first = _hold(admin, streamer, rid)
    assert first.status_code == 201, first.text
    assert _hold(admin, streamer, rid).json()['id'] == first.json()['id']
    assert _hold(admin, streamer, rid, key='fraude-666-2').status_code == 409
    assert first.json()['decision_due'] == '2026-12-16'
    commission = _commission(rid)
    assert commission['status'] == 'held'
    r = admin.post(f"/admin/streamers/commissions/{commission['id']}/release",
                   json={'reason': 'tentativa', 'expected_version': commission['version'],
                         'idempotency_key': 'libera-comum'})
    assert r.status_code == 409 and r.json()['code'] == 'fraud_review_open', r.text
    assert _decision(admin, first.json()['id'], decision).status_code == 200
    assert _decision(admin, first.json()['id'], decision).status_code == 200
    assert _commission(rid)['status'] == final


def test_retencao_antes_da_apuracao_vale_quando_a_comissao_nasce(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    assert _hold(admin, streamer, rid).status_code == 201
    _play(freeze, player, rid)
    assert _commission(rid)['status'] == 'held'
    with tx() as conn:
        assert streamer_fraud.listing(conn, streamer['id'])[0]['overdue'] is False


def test_retencao_recusa_venda_de_outro_streamer(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, rid, _ = _buy(world, freeze)
    other = admin.post('/admin/streamers', json={'name': 'Outra', 'platforms': ['kick'], 'commission_bps': 500}).json()
    assert _hold(admin, other, rid).status_code == 404
    with tx() as conn:
        assert streamers.detail(conn, streamer['id'])['redemptions']


def _deliveries(code):
    with tx() as conn:
        return all_(conn, 'select * from notification_deliveries where event_code=%s order by created_at, id', (code,))


def _bell(user, code):
    with tx() as conn:
        return all_(conn, 'select * from notifications where user_id=%s and event_code=%s', (user['id'], code))


def test_aviso_de_encerramento_sai_no_portal_e_por_email_com_a_data_do_envio(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    freeze(at(2, 9))
    assert _post(admin, streamer, 'terminate').status_code == 200
    streamer_partnership.run()
    assert len(_bell(user, notices.END_NOTICE)) == 1
    [queued] = _deliveries(notices.END_NOTICE)
    assert _state(streamer)['effective_date'] is None
    sent = []
    monkeypatch.setattr(notifications, 'send_email', lambda *a, **k: sent.append(a) or 'id-666')
    freeze(at(4, 10))                                   # o e-mail só sai dois dias depois
    notifications.process_deliveries(only_id=str(queued['id']))
    streamer_partnership.run()
    assert _state(streamer)['effective_date'] == date(2026, 12, 15)
    assert '15/12/2026' in sent[0][2]
    assert len(_bell(user, notices.DATE_SET)) == 1


def test_email_que_desistiu_e_refeito_e_desistencia_descarta_o_pendente(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    _linked(streamer)
    assert _post(admin, streamer, 'terminate').status_code == 200
    with tx() as conn:
        conn.execute("update notification_deliveries set status='failed', attempts=max_attempts where event_code=%s",
                     (notices.END_NOTICE,))
    streamer_partnership.run()
    streamer_partnership.run()
    first, second = _deliveries(notices.END_NOTICE)
    assert second['status'] == 'pending'
    assert _post(admin, streamer, 'terminate/cancel').status_code == 200
    sent = []
    monkeypatch.setattr(notifications, 'send_email', lambda *a, **k: sent.append(a) or 'id-666')
    notifications.process_deliveries(only_id=str(second['id']))
    assert not sent and _deliveries(notices.END_NOTICE)[1]['status'] == 'skipped'


def test_pausa_avisa_na_hora_e_de_novo_perto_do_fim(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    assert len(_bell(user, notices.PAUSED)) == 1 and len(_deliveries(notices.PAUSED)) == 1
    freeze(at(28, 9))
    streamer_partnership.run()
    streamer_partnership.run()
    assert len(_deliveries(notices.PAUSE_ENDING)) == 1


def test_com_os_avisos_desligados_nada_e_enfileirado(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    monkeypatch.setattr(notices, 'flags', lambda stored: (False, False))
    assert _post(admin, streamer, 'pause').status_code == 200
    assert _post(admin, streamer, 'terminate').status_code == 200
    streamer_partnership.run()
    with tx() as conn:
        assert not all_(conn, "select 1 from notification_deliveries where event_code like 'streamer_partnership%%'")
        assert not all_(conn, "select 1 from notifications where event_code like 'streamer_partnership%%'")
    state = _state(streamer)
    assert state['notices_enabled'] is False and state['can_request_exit'] is False


def test_so_a_fraude_segurando_a_venda_libera_a_parte_do_proprietario(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    hold = _hold(admin, streamer, rid).json()
    with tx() as conn:
        assert streamer_commissions.held_only_by_fraud(conn, rid) is True
    assert _decision(admin, hold['id'], 'release').status_code == 200
    with tx() as conn:
        assert streamer_commissions.held_only_by_fraud(conn, rid) is False


def test_exclusao_de_conta_limpa_o_email_de_cadastro_sem_vinculo(world, freeze):
    admin, streamer = _setup(world, freeze)
    user = make_user('dona_sem_vinculo')
    with tx() as conn:
        conn.execute('update streamers set email=%s, owner_user_id=%s where id=%s',
                     (user['email'], user['id'], streamer['id']))
    assert _post(admin, streamer, 'pause').status_code == 200
    assert _post(admin, streamer, 'terminate').status_code == 200
    with tx() as conn:
        streamers.release_account(conn, user['id'], user['email'], email_verified=True)
    for code in (notices.PAUSED, notices.END_NOTICE):
        [row] = _deliveries(code)
        assert (row['status'], row['to_address'], row['payload']) == ('skipped', None, {})


def test_retorno_retido_avisa_a_equipe_por_email_com_os_avisos_desligados(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    monkeypatch.setattr(notices, 'flags', lambda stored: (False, False))
    assert _post(admin, streamer, 'pause').status_code == 200

    def refuse(*args, **kwargs):
        raise AppError(409, 'pix_required', 'sem recebimento')

    monkeypatch.setattr(streamers, '_require_receiving', refuse)
    freeze(at(2, 9, month=1, year=2027))
    streamer_partnership.run()
    assert _deliveries(notices.STAFF_RETURN_HELD)
    assert not _deliveries(notices.PAUSED)


def test_email_do_pedido_de_saida_que_desistiu_e_refeito(world, freeze):
    _, streamer = _setup(world, freeze)
    person, _ = _linked(streamer)
    assert person.post('/streamer/partnership/exit', json={'idempotency_key': 'saida-666-9'}).status_code == 200
    with tx() as conn:
        conn.execute("update notification_deliveries set status='failed', attempts=max_attempts where event_code=%s",
                     (notices.EXIT_NOTICE,))
    streamer_partnership.run()
    streamer_partnership.run()
    assert [d['status'] for d in _deliveries(notices.EXIT_NOTICE)] == ['failed', 'pending']


def test_desistir_do_encerramento_com_retorno_retido_nao_diz_que_o_cupom_esta_ativo(world, freeze):
    admin, streamer = _setup(world, freeze)
    _, user = _linked(streamer)
    assert _post(admin, streamer, 'pause').status_code == 200
    with tx() as conn:   # pausa antiga: sem prazo registrado, o cupom segue pausado
        conn.execute('update streamer_partnerships set paused_at=null, pause_until=null, state=%s where streamer_id=%s',
                     ('active', streamer['id']))
    assert _post(admin, streamer, 'terminate').status_code == 200
    assert _post(admin, streamer, 'terminate/cancel').status_code == 200
    [bell] = _bell(user, notices.CANCELLED)
    assert 'segue pausado' in bell['body']
