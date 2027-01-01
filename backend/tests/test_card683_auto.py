"""A automação só é testada em banco descartável; nenhum Pix é executado."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.services import payments, streamer_review_auto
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
        conn.execute("update streamer_commissions set status='held',hold_reason='Análise' where id=%s", (commission['id'],))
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
