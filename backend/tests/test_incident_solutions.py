"""MEL-0091: base de soluções aprovadas para incidentes de abertura."""
from datetime import timedelta

from app.core import timeutil
from app.core.db import tx
from app.services import preparation
from conftest import admin_api, login, make_user
from test_ps5_cloud_incidents import _StubAdapter, _cloud_res, _setup_prepared_reservation


def _body(world, **extra):
    return {'game_id': str(world['game']['id']), 'reason': 'palavra_bloqueada',
            'rule': 'algo deu errado com este jogo', 'guidance': 'Pedir ao dono para aceitar o aviso do jogo no console.', **extra}


def test_solucao_nasce_pendente_e_so_superadmin_aprova(world):
    chefe, _ = admin_api('chefe_sol', 'admin')
    boss, _ = admin_api('boss_sol', 'superadmin')
    made = chefe.post('/admin/incidents/solutions', json=_body(world))
    assert made.status_code == 201, made.text
    sid = made.json()['id']
    assert made.json()['status'] == 'pending'
    assert chefe.post(f'/admin/incidents/solutions/{sid}/approve').status_code == 403
    approved = boss.post(f'/admin/incidents/solutions/{sid}/approve')
    assert approved.status_code == 200, approved.text
    assert approved.json()['status'] == 'approved' and approved.json()['approved_at']
    assert boss.post(f'/admin/incidents/solutions/{sid}/approve').status_code == 409


def test_operador_nao_cria_e_duplicada_e_recusada(world):
    op, _ = admin_api('op_sol', 'operator')
    assert op.post('/admin/incidents/solutions', json=_body(world)).status_code == 403
    chefe, _ = admin_api('chefe_dup', 'admin')
    assert chefe.post('/admin/incidents/solutions', json=_body(world)).status_code == 201
    dup = chefe.post('/admin/incidents/solutions', json=_body(world))
    assert dup.status_code == 409 and dup.json()['code'] == 'duplicate_solution'
    assert chefe.post('/admin/incidents/solutions', json=_body(world, guidance='curto')).status_code == 422


def test_nova_aprovacao_aposenta_a_anterior_e_so_uma_fica_aprovada(world):
    boss, _ = admin_api('boss_troca', 'superadmin')
    first = boss.post('/admin/incidents/solutions', json=_body(world)).json()['id']
    second = boss.post('/admin/incidents/solutions', json=_body(world, guidance='Nova orientação revisada para o mesmo caso.')).json()['id']
    assert boss.post(f'/admin/incidents/solutions/{first}/approve').status_code == 200
    assert boss.post(f'/admin/incidents/solutions/{second}/approve').status_code == 200
    rows = {r['id']: r['status'] for r in boss.get('/admin/incidents/solutions').json()}
    assert rows[first] == 'retired' and rows[second] == 'approved'
    assert boss.post(f'/admin/incidents/solutions/{second}/retire').status_code == 200
    assert boss.post(f'/admin/incidents/solutions/{second}/retire').status_code == 409


def test_incidente_so_mostra_solucao_aprovada_do_mesmo_jogo_motivo_e_regra(world, monkeypatch):
    monkeypatch.setattr(preparation, 'notify_staff', lambda conn, event, variables, dedupe, link: None)
    r, p = _setup_prepared_reservation(world, 'cloud_inc_sol')
    n = timeutil.now()
    rule = {'reason': 'palavra_bloqueada', 'rule': 'algo deu errado com este jogo'}
    with tx() as conn:
        assert preparation._finish(conn, r, p, _StubAdapter(), _cloud_res((n + timedelta(minutes=10)).timestamp(), rule), None, n) == 'pending'
    boss, _ = admin_api('boss_incid', 'superadmin')

    def solution_of_first():
        rows = boss.get('/admin/incidents/cloud').json()
        assert rows
        return rows[0]['solution_guidance']

    pending = boss.post('/admin/incidents/solutions', json=_body(world)).json()['id']
    assert solution_of_first() is None                       # pendente não vale
    other_rule = boss.post('/admin/incidents/solutions', json=_body(world, rule='outra regra')).json()['id']
    assert boss.post(f'/admin/incidents/solutions/{other_rule}/approve').status_code == 200
    assert solution_of_first() is None                       # regra diferente não generaliza
    assert boss.post(f'/admin/incidents/solutions/{pending}/approve').status_code == 200
    assert solution_of_first() == 'Pedir ao dono para aceitar o aviso do jogo no console.'
    assert boss.post(f'/admin/incidents/solutions/{pending}/retire').status_code == 200
    assert solution_of_first() is None                       # aposentada deixa de valer
