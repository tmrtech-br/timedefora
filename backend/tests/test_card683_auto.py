"""A automação só é testada em banco descartável; nenhum Pix é executado."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Event

import pytest
from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.services import payments, streamer_commissions, streamer_review_auto, streamer_review_notices
from app.services.streamer_review_deadline import BRASILIA, deadline_date
from conftest import admin_api
from test_card499_streamers import _buy, _commission, _payment, _play, _setup


def _scenario(world, freeze):
    admin, _ = _setup(world, freeze)
    with tx() as conn:
        year = one(conn, 'select extract(year from now() at time zone %s)::int as ano', ('America/Sao_Paulo',))['ano']
        conn.execute("insert into global_settings(key,value) values ('streamer_review_holidays',%s) on conflict (key) do update set value=excluded.value",
                     (Jsonb([f'{year}-01-01', f'{year + 1}-01-01']),))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    with tx() as conn:
        hold = one(conn, 'select held_at from streamer_review_holds where commission_id=%s and ended_at is null', (commission['id'],))
    return admin, rid, commission, hold['held_at']


def _delay(admin, commission):
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/platform-delay", json={
        'reason': 'Atraso da equipe', 'idempotency_key': 'atraso-683'})
    assert response.status_code == 200, response.text


def _enabled(value):
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('streamer_review_auto_release_enabled',%s) on conflict (key) do update set value=excluded.value", (Jsonb(value),))


def test_liberacao_desligada_sem_atraso_e_idempotente(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    freeze(held_at + timedelta(days=35))
    assert streamer_review_auto.run() == 0
    _enabled(True)
    assert streamer_review_auto.run() == 0
    admin, _ = admin_api('chefe683atual')
    _delay(admin, commission)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: streamer_review_auto.run(), range(2))) == 1
    assert streamer_review_auto.run() == 0
    with tx() as conn:
        assert one(conn, 'select status from streamer_commissions where id=%s', (commission['id'],))['status'] == 'eligible'
        assert one(conn, 'select count(*) n from streamer_review_auto_releases')['n'] == 1
        assert one(conn, "select count(*) n from audit_logs where action='streamer.commission_auto_released'")['n'] == 1
        assert one(conn, 'select count(*) n from streamer_payouts')['n'] == 0


def test_calendario_incompleto_bloqueia_e_correcao_so_superadmin(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    with tx() as conn:
        snapshot = one(conn, 'select original_holidays from streamer_review_holds where commission_id=%s', (commission['id'],))['original_holidays']
    freeze(held_at + timedelta(days=35))
    admin, _ = admin_api('chefe683cal')
    _enabled(True)
    with tx() as conn:
        conn.execute("update global_settings set value=%s where key='streamer_review_auto_release_enabled'", (Jsonb(False),))
    url = f"/admin/streamers/commissions/{commission['id']}/review-calendar"
    regular, _ = admin_api('admin683cal', role='admin')
    year = held_at.year
    assert regular.post(url, json={'holidays': [f'{year-1}-12-25'], 'reason': 'Correção de calendário'}).status_code == 403
    assert admin.post(url, json={'holidays': ['data inválida'], 'reason': 'Correção de calendário'}).status_code == 422
    assert admin.post(url, json={'holidays': [f'{year-1}-12-25'], 'reason': 'Correção de calendário'}).status_code == 200
    _enabled(True)
    assert streamer_review_auto.run() == 0
    assert admin.post(url, json={'holidays': [f'{year}-01-01',f'{year+1}-01-01'], 'reason': 'Correção de calendário'}).status_code == 200
    with tx() as conn:
        assert one(conn, 'select original_holidays from streamer_review_holds where commission_id=%s', (commission['id'],))['original_holidays'] == snapshot
        assert one(conn, "select count(*) n from audit_logs where action='streamer.commission_calendar_corrected'")['n'] == 2
    assert streamer_review_auto.run() == 1


@pytest.mark.parametrize('cause', ['provider_reversal', 'failed_refund'])
def test_estorno_no_inicio_guarda_base_bancaria_com_causa_prioritaria(world, freeze, cause):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        payment = _payment(rid)
        if cause == 'provider_reversal':
            conn.execute("update payments set status='refunded' where id=%s", (payment['id'],))
        else:
            insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': rid,
                   'amount_cents': 100, 'reason': 'Teste', 'status': 'failed'})
        conn.execute("update streamer_commissions set status='held',hold_reason='Incidente em aberto' where id=%s", (commission['id'],))
        basis = one(conn, '''select b.basis,b.evidence,h.original_basis,h.original_external_days from streamer_review_basis b
             join streamer_review_holds h on h.id=b.hold_id where h.commission_id=%s''', (commission['id'],))
    assert basis['basis'] == 'bank_dispute'
    assert basis['evidence'][cause] is True
    assert basis['original_basis'] == 'general' and basis['original_external_days'] == 30


@pytest.mark.parametrize('block', ['incident', 'cancellation', 'reschedule'])
def test_impedimento_aberto_mantem_retido(world, freeze, monkeypatch, block):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    freeze(held_at + timedelta(days=35))
    _enabled(True)
    original = streamer_review_auto.streamer_commissions._facts
    def facts(conn, root_id, chain):
        result = original(conn, root_id, chain)
        if block == 'incident':
            result['incidents'].append({'resolved_at': None})
        elif block == 'cancellation':
            result['pending_cancel'] = True
        else:
            result['replacement'] = 'awaiting'
        return result
    monkeypatch.setattr(streamer_review_auto.streamer_commissions, '_facts', facts)
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'


def test_evidencia_historica_desconhecida_nao_e_liberada(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    with tx() as conn:
        # Reconstitui o resultado do backfill de um ciclo geral antigo, sem alterar a fotografia da retenção.
        conn.execute('alter table streamer_review_basis disable trigger streamer_review_basis_immutable')
        conn.execute("update streamer_review_basis set basis='unknown' where hold_id=(select id from streamer_review_holds where commission_id=%s and ended_at is null)", (commission['id'],))
        conn.execute('alter table streamer_review_basis enable trigger streamer_review_basis_immutable')
    freeze(held_at + timedelta(days=35))
    _enabled(True)
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'
    new_admin, _ = admin_api('admin683consulta')
    queue = new_admin.get('/admin/streamers/commissions/review')
    assert queue.status_code == 200
    assert next(row for row in queue.json() if row['id'] == str(commission['id']))['review_auto_status'] == 'evidencia_insuficiente'


def test_falha_de_auditoria_reverte_liberacao(world, freeze, monkeypatch):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    freeze(held_at + timedelta(days=35))
    _enabled(True)
    def failure(*args, **kwargs):
        raise RuntimeError('falha simulada')
    monkeypatch.setattr(streamer_review_auto, 'audit_event', failure)
    assert streamer_review_auto.run() == 0
    with tx() as conn:
        assert one(conn, 'select status from streamer_commissions where id=%s', (commission['id'],))['status'] == 'held'
        assert one(conn, 'select count(*) n from streamer_review_auto_releases')['n'] == 0


def test_prazo_bancario_nao_libera_antes_dos_trinta_dias(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    _enabled(True)
    freeze(held_at + timedelta(days=29))
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'
    freeze(held_at + timedelta(days=32))
    assert streamer_review_auto.run() == 1


@pytest.mark.parametrize('cause', ['provider_reversal', 'failed_refund'])
def test_estorno_exige_trinta_dias_para_liberacao(world, freeze, cause):
    admin, _ = _setup(world, freeze)
    with tx() as conn:
        year = one(conn, 'select extract(year from now() at time zone %s)::int as ano', ('America/Sao_Paulo',))['ano']
        conn.execute("insert into global_settings(key,value) values ('streamer_review_holidays',%s) on conflict (key) do update set value=excluded.value",
                     (Jsonb([f'{year}-01-01', f'{year+1}-01-01']),))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        payment = _payment(rid)
        if cause == 'provider_reversal':
            conn.execute("update payments set status='refunded' where id=%s", (payment['id'],))
        else:
            insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': rid,
                   'amount_cents': 100, 'reason': 'Teste', 'status': 'failed'})
        conn.execute('update streamer_commissions set status=%s,hold_reason=%s where id=%s',
                     ('held', streamer_commissions.CAUSE_MESSAGES[cause], commission['id']))
        held_at = one(conn, 'select held_at from streamer_review_holds where commission_id=%s', (commission['id'],))['held_at']
    _delay(admin, commission)
    _enabled(True)
    freeze(held_at + timedelta(days=29))
    assert streamer_review_auto.run() == 0
    freeze(held_at + timedelta(days=32))
    assert streamer_review_auto.run() == 1
    assert _commission(rid)['status'] == 'eligible'


def test_pagamento_em_alteracao_bloqueia_liberacao_ate_proxima_tentativa(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    freeze(held_at + timedelta(days=35))
    _enabled(True)
    with tx() as conn:
        conn.execute('select id from payments where reservation_id=%s for update', (rid,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(streamer_review_auto.run).result(timeout=10) == 0
        assert one(conn, 'select status from streamer_commissions where id=%s', (commission['id'],))['status'] == 'held'
    assert streamer_review_auto.run() == 1


def test_refresh_concorrente_nao_libera_ate_concluir(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    _enabled(True)
    freeze(held_at + timedelta(days=35))
    locked, release = Event(), Event()
    def refresh():
        with tx() as conn:
            streamer_commissions.refresh(conn, rid)
            locked.set()
            assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(refresh)
        try:
            assert locked.wait(10)
            assert streamer_review_auto.run() == 0
        finally:
            release.set()
        future.result(timeout=10)
    assert streamer_review_auto.run() == 1


def test_contestacao_posterior_usa_prazo_externo_e_exige_revisao_manual(world, freeze):
    admin, streamer = _setup(world, freeze)
    with tx() as conn:
        year = one(conn, 'select extract(year from now() at time zone %s)::int as ano', ('America/Sao_Paulo',))['ano']
        conn.execute("insert into global_settings(key,value) values ('streamer_review_holidays',%s) on conflict (key) do update set value=excluded.value", (Jsonb([f'{year}-01-01',f'{year+1}-01-01']),))
        conn.execute("update streamers set email='streamer683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        conn.execute('update streamer_commissions set status=%s,hold_reason=%s where id=%s',
                     ('held', streamer_commissions.CAUSE_MESSAGES['session_end_review'], commission['id']))
        hold = one(conn, 'select h.held_at,b.basis from streamer_review_holds h join streamer_review_basis b on b.hold_id=h.id where h.commission_id=%s', (commission['id'],))
    assert hold['basis'] == 'general'
    _delay(admin, commission)
    after_eleven = deadline_date(hold['held_at'], 11, 'business', set())
    freeze(datetime.combine(after_eleven, time(12), tzinfo=BRASILIA))
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    _enabled(True)
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'
    new_admin, _ = admin_api('admin683bancario')
    queue = new_admin.get('/admin/streamers/commissions/review').json()
    item = next(row for row in queue if row['id'] == str(commission['id']))
    assert (item['review_auto_status'], item['review_deadline_days'], item['review_deadline_type']) == ('revisao_bancaria_posterior', 30, 'calendar')
    assert streamer_review_notices.run() >= 1
    with tx() as conn:
        notice = one(conn, "select payload from notification_deliveries where event_code='streamer_review_held' order by created_at desc limit 1")
    assert notice['payload']['prazo'] == '30 dias corridos'
    freeze(hold['held_at'] + timedelta(days=40))
    assert streamer_review_auto.run() == 0
    with tx() as conn:
        conn.execute("update payments set status='approved' where reservation_id=%s", (rid,))
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['session_end_review'], commission['id']))
    updated_admin, _ = admin_api('admin683bancario40')
    assert updated_admin.post(f"/admin/streamers/commissions/{commission['id']}/platform-delay", json={
        'reason': 'Atraso revisto', 'idempotency_key': 'novo-atraso-683'}).status_code == 200
    assert streamer_review_auto.run() == 0


def test_atraso_ligado_a_causa_pode_ser_revogado(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    body = {'reason': 'Atraso da equipe', 'idempotency_key': 'atraso-683'}
    root = f"/admin/streamers/commissions/{commission['id']}/platform-delay"
    event = admin.post(root, json=body)
    assert event.status_code == 200
    revoked = admin.post(f"{root}/{event.json()['event_id']}/revoke", json={'reason': 'Registro equivocado', 'idempotency_key': 'revoga-683'})
    assert revoked.status_code == 200
    assert admin.post(f"{root}/{event.json()['event_id']}/revoke", json={'reason': 'Registro equivocado', 'idempotency_key': 'revoga-683'}).json() == revoked.json()
    freeze(held_at + timedelta(days=35))
    _enabled(True)
    assert streamer_review_auto.run() == 0
    admin, _ = admin_api('admin683atraso')
    assert admin.post(root, json={'reason': 'Atraso confirmado', 'idempotency_key': 'atraso-684'}).status_code == 200
    assert streamer_review_auto.run() == 1


def test_atraso_anterior_a_mudanca_de_causa_nao_autoriza(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    with tx() as conn:
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['session_end_review'], commission['id']))
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['chargeback'], commission['id']))
    _enabled(True)
    freeze(held_at + timedelta(days=35))
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'


def test_pagamento_nao_identificado_exige_revisao_manual(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    with tx() as conn:
        conn.execute("update payments set status='pending' where reservation_id=%s", (rid,))
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s',
                     (streamer_commissions.CAUSE_MESSAGES['missing_payment'], commission['id']))
    _delay(admin, commission)
    _enabled(True)
    freeze(held_at + timedelta(days=35))
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'


def test_correcao_de_calendario_em_lote_e_atomica(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    regular, _ = admin_api('admin683lote', role='admin')
    url = '/admin/streamers/commissions/review-calendars'
    body = {'commission_ids': [str(commission['id'])], 'holidays': ['2027-01-01'], 'reason': 'Calendário revisado'}
    assert regular.post(url, json=body).status_code == 403
    assert admin.post(url, json={**body, 'commission_ids': body['commission_ids'] * 2}).status_code == 422
    invalid = {**body, 'commission_ids': body['commission_ids'] + ['ffffffff-ffff-ffff-ffff-ffffffffffff']}
    assert admin.post(url, json=invalid).status_code == 404
    with tx() as conn:
        assert one(conn, 'select count(*) n from streamer_review_calendar_corrections')['n'] == 0
    assert admin.post(url, json=body).status_code == 200
    with tx() as conn:
        assert one(conn, 'select count(*) n from streamer_review_calendar_corrections')['n'] == 1


def test_vencimento_util_libera_apenas_no_dia_seguinte(world, freeze):
    admin, _ = _setup(world, freeze)
    with tx() as conn:
        year = one(conn, 'select extract(year from now() at time zone %s)::int as ano', ('America/Sao_Paulo',))['ano']
        conn.execute("insert into global_settings(key,value) values ('streamer_review_holidays',%s) on conflict (key) do update set value=excluded.value",
                     (Jsonb([f'{year}-01-01',f'{year+1}-01-01']),))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='failure' where id=%s", (commission['session_id'],))
        conn.execute('update streamer_commissions set status=%s,hold_reason=%s where id=%s',
                     ('held', streamer_commissions.CAUSE_MESSAGES['session_end_review'], commission['id']))
        held_at = one(conn, 'select held_at from streamer_review_holds where commission_id=%s', (commission['id'],))['held_at']
    _delay(admin, commission)
    _enabled(True)
    due = deadline_date(held_at, 10, 'business', {datetime(year, 1, 1).date(), datetime(year+1, 1, 1).date()})
    freeze(datetime.combine(due, time(23, 59), tzinfo=BRASILIA))
    assert streamer_review_auto.run() == 0
    freeze(datetime.combine(due + timedelta(days=1), time(0), tzinfo=BRASILIA))
    assert streamer_review_auto.run() == 1


@pytest.mark.parametrize('external_kind', ['chargeback', 'provider_reversal', 'failed_refund'])
def test_fato_externo_gera_novo_aviso_mesmo_sem_mudanca_de_causa(world, freeze, external_kind):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        conn.execute('update streamer_commissions set status=%s,hold_reason=%s where id=%s',
                     ('held', streamer_commissions.CAUSE_MESSAGES['open_incident'], commission['id']))
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        old = one(conn, "select id from notification_deliveries where event_code='streamer_review_held'")
        if external_kind == 'failed_refund':
            payment = _payment(rid)
            insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': rid,
                   'amount_cents': 100, 'reason': 'Teste', 'status': 'failed'})
        else:
            conn.execute('update payments set status=%s where reservation_id=%s',
                         ('charged_back' if external_kind == 'chargeback' else 'refunded', rid))
    assert streamer_review_notices.run() == 1
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        rows = conn.execute("select payload from notification_deliveries where event_code='streamer_review_held'").fetchall()
    assert len(rows) == 2 and {r['payload']['prazo'].split(' (')[0] for r in rows} == {'10 dias úteis', '30 dias corridos'}
    from app.services import notifications
    assert notifications.process_deliveries(only_id=str(old['id']))['sent'] == 0
    with tx() as conn:
        assert one(conn, 'select status from notification_deliveries where id=%s', (old['id'],))['status'] == 'skipped'
        conn.execute("update payments set status='approved' where reservation_id=%s", (rid,))
        if external_kind == 'failed_refund':
            conn.execute("update refunds set status='completed' where reservation_id=%s", (rid,))
        marker = one(conn, "select count(*) n from streamer_review_history where event='external_evidence'")
    assert marker['n'] == 1
    with tx() as conn:
        row = one(conn, f"select {streamer_commissions.external_facts_sql('c')} as flag from streamer_commissions c where c.id=%s", (commission['id'],))
    assert row['flag'] is True


def test_prazo_externo_nao_antecipa_antes_de_trinta_dias(world, freeze):
    admin, _ = _setup(world, freeze)
    with tx() as conn:
        year = one(conn, 'select extract(year from now() at time zone %s)::int as ano', ('America/Sao_Paulo',))['ano']
        for key, value in [('streamer_review_holidays', [f'{year}-01-01', f'{year+1}-01-01']), ('streamer_review_external_days', 5)]:
            conn.execute('insert into global_settings(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value', (key, Jsonb(value)))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    with tx() as conn:
        held_at = one(conn, 'select held_at from streamer_review_holds where commission_id=%s', (commission['id'],))['held_at']
    _delay(admin, commission)
    _enabled(True)
    freeze(held_at + timedelta(days=10))
    assert streamer_review_auto.run() == 0
    freeze(held_at + timedelta(days=32))
    assert streamer_review_auto.run() == 1


def test_novo_estorno_posterior_a_retencao_bancaria_exige_revisao(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    with tx() as conn:
        payment = _payment(rid)
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': rid,
               'amount_cents': 100, 'reason': 'Teste', 'status': 'failed'})
    _enabled(True)
    freeze(held_at + timedelta(days=40))
    assert streamer_review_auto.run() == 0
    assert _commission(rid)['status'] == 'held'
    fresh_admin, _ = admin_api('admin683externo')
    row = next(x for x in fresh_admin.get('/admin/streamers/commissions/review').json() if x['id'] == str(commission['id']))
    assert row['review_auto_status'] == 'revisao_bancaria_posterior'


def test_repeticao_de_mesmo_estado_bancario_nao_cria_fato_novo(world, freeze):
    admin, rid, commission, held_at = _scenario(world, freeze)
    _delay(admin, commission)
    with tx() as conn:
        conn.execute("update payments set status='charged_back' where reservation_id=%s", (rid,))
        assert one(conn, "select count(*) n from streamer_review_history where event='external_evidence'")['n'] == 0
    _enabled(True)
    freeze(held_at + timedelta(days=35))
    assert streamer_review_auto.run() == 1


def test_fato_bancario_apos_encerramento_nao_repete_resultado(world, freeze):
    _, streamer = _setup(world, freeze)
    with tx() as conn:
        conn.execute("update streamers set email='canal683@exemplo.com' where id=%s", (streamer['id'],))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        conn.execute('update streamer_commissions set status=%s,hold_reason=%s where id=%s',
                     ('held', streamer_commissions.CAUSE_MESSAGES['open_incident'], commission['id']))
        conn.execute("update streamer_commissions set status='cancelled' where id=%s", (commission['id'],))
    assert streamer_review_notices.run() == 1
    with tx() as conn:
        conn.execute("update payments set status='charged_back' where reservation_id=%s", (rid,))
    assert streamer_review_notices.run() == 0
    with tx() as conn:
        assert one(conn, "select count(*) n from notification_deliveries where event_code='streamer_review_cancelled'")['n'] == 1
