"""Card 551: encerramento automático de incidentes agent_offline e rotina de saneamento (--dry-run/--apply)."""
from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app import worker
from app.core import security
from app.core.db import all_, insert, one, tx
from app.gamebridge.registry import _ADAPTERS
from tests.conftest import Api, admin_api, at, login, make_user, reserve

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _make_real_agent_and_console(code: str, name: str, token: str, now, *, status: str = 'online',
                                 agent_status: str = 'online', last_heartbeat_at=None,
                                 deleted_at=None):
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")
        ag = insert(conn, 'console_agents', {
            'name': f'ag-{code.lower()}',
            'host_name': f'host-{code.lower()}',
            'is_simulated': False,
            'status': agent_status,
            'credential_hash': security.sha256(token),
            'last_heartbeat_at': last_heartbeat_at,
        })
        c = insert(conn, 'consoles', {
            'code': code,
            'name': name,
            'platform_id': plat['id'],
            'status': status,
            'agent_id': ag['id'],
            'deleted_at': deleted_at,
        })
        insert(conn, 'console_connection_configs', {
            'console_id': c['id'],
            'method': 'remote_play_chiaki',
            'agent_id': ag['id'],
            'internal_host': '192.168.0.50',
            'connection_status': 'online' if status == 'online' else 'offline',
            'video_validated_at': now,
            'audio_validated_at': now,
            'control_validated_at': now,
            'heartbeat_validated_at': now,
            'validated_at': now,
        })
    return ag, c


def test_agent_offline_auto_closed_on_heartbeat_and_idempotent(freeze):
    t0 = at(2, 8, 0)
    freeze(t0)
    token = 'tok-card551-hb-1'
    ag, console = _make_real_agent_and_console('PS5-551A', 'PS5 551 A', token, t0, last_heartbeat_at=t0)
    api = Api()

    # 1. Agente para de enviar heartbeat -> worker marca offline e abre incidente agent_offline
    t1 = t0 + timedelta(minutes=3)
    freeze(t1)
    worker.tick()

    with tx() as conn:
        assert one(conn, 'select status from consoles where id=%s', (console['id'],))['status'] == 'offline'
        assert one(conn, 'select status from console_agents where id=%s', (ag['id'],))['status'] == 'offline'
        inc = one(conn, "select * from service_incidents where console_id=%s and kind='agent_offline'", (console['id'],))
        assert inc is not None
        assert inc['resolved_at'] is None
        assert inc['compensation_notes'] is None

    # 2. Agente volta e envia heartbeat -> incidente fechado automaticamente com nota (sem apagar histórico)
    t2 = t1 + timedelta(minutes=2)
    freeze(t2)
    resp = api.post('/agents/heartbeat', json={'agent_version': '1.2.3', 'consoles': []},
                    headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 200, resp.text

    with tx() as conn:
        assert one(conn, 'select status from console_agents where id=%s', (ag['id'],))['status'] == 'online'
        closed = one(conn, 'select * from service_incidents where id=%s', (inc['id'],))
        assert closed is not None  # histórico preservado
        assert closed['resolved_at'] == t2
        assert closed['compensation'] == 'none'
        assert closed['compensation_notes'] and 'heartbeat' in closed['compensation_notes'].lower()
        audits = all_(conn, "select * from audit_logs where action='incident.resolved' and record_id=%s",
                      (str(inc['id']),))
        assert len(audits) == 1
        assert audits[0]['details'].get('auto_resolved') is True

    # 3. Novo heartbeat e tick do worker -> idempotente (não altera resolved_at/nota nem duplica auditoria)
    t3 = t2 + timedelta(seconds=30)
    freeze(t3)
    resp2 = api.post('/agents/heartbeat', json={'agent_version': '1.2.3', 'consoles': []},
                     headers={'Authorization': f'Bearer {token}'})
    assert resp2.status_code == 200, resp2.text
    worker.tick()

    with tx() as conn:
        assert one(conn, 'select status from consoles where id=%s', (console['id'],))['status'] == 'online'
        still = one(conn, 'select * from service_incidents where id=%s', (inc['id'],))
        assert still['resolved_at'] == t2
        assert still['compensation_notes'] == closed['compensation_notes']
        audits = all_(conn, "select * from audit_logs where action='incident.resolved' and record_id=%s",
                      (str(inc['id']),))
        assert len(audits) == 1


def test_simulated_console_auto_closed_when_worker_recovers_health(world, freeze):
    t0 = at(2, 8, 0)
    freeze(t0)
    cid = world['console']['id']
    _ADAPTERS['simulated'].fail_health.add(str(cid))
    worker.tick()

    with tx() as conn:
        inc = one(conn, "select * from service_incidents where console_id=%s and kind='agent_offline'", (cid,))
        assert inc is not None and inc['resolved_at'] is None

    t1 = at(2, 8, 5)
    freeze(t1)
    _ADAPTERS['simulated'].fail_health.clear()
    worker.tick()

    with tx() as conn:
        assert one(conn, 'select status from consoles where id=%s', (cid,))['status'] == 'online'
        closed = one(conn, 'select * from service_incidents where id=%s', (inc['id'],))
        assert closed is not None
        assert closed['resolved_at'] == t1
        assert closed['compensation'] == 'none'
        assert closed['compensation_notes'] and 'automaticamente' in closed['compensation_notes'].lower()

    # Idempotente no próximo tick
    t2 = at(2, 8, 10)
    freeze(t2)
    worker.tick()
    with tx() as conn:
        still = one(conn, 'select * from service_incidents where id=%s', (inc['id'],))
        assert still['resolved_at'] == t1
        assert len(all_(conn, "select id from audit_logs where action='incident.resolved' and record_id=%s",
                        (str(inc['id']),))) == 1


def test_other_incidents_and_reservation_linked_incidents_are_not_auto_closed(world, freeze):
    t0 = at(2, 7, 30)
    freeze(t0)
    user = login(make_user('jog_551'))
    res = reserve(user, world, 10)
    assert res.status_code == 201, res.text
    reservation_id = res.json()['id']

    token_a = 'tok-card551-iso-a'
    token_b = 'tok-card551-iso-b'
    _, console_a = _make_real_agent_and_console('PS5-551B', 'PS5 551 B', token_a, t0,
                                                status='offline', agent_status='offline',
                                                last_heartbeat_at=t0 - timedelta(minutes=10))
    _, console_b = _make_real_agent_and_console('PS5-551C', 'PS5 551 C', token_b, t0,
                                                status='offline', agent_status='offline',
                                                last_heartbeat_at=t0 - timedelta(minutes=10))

    with tx() as conn:
        inc_target = insert(conn, 'service_incidents', {
            'console_id': console_a['id'], 'kind': 'agent_offline',
            'description': 'Agente A offline', 'started_at': t0 - timedelta(minutes=5),
        })
        inc_console_fail = insert(conn, 'service_incidents', {
            'console_id': console_a['id'], 'kind': 'console_failure',
            'description': 'Console A travou', 'started_at': t0 - timedelta(minutes=5),
        })
        inc_stream_fail = insert(conn, 'service_incidents', {
            'console_id': console_a['id'], 'kind': 'stream_failure',
            'description': 'Stream A caiu', 'started_at': t0 - timedelta(minutes=5),
        })
        inc_other = insert(conn, 'service_incidents', {
            'console_id': console_a['id'], 'kind': 'other',
            'description': 'Outro problema A', 'started_at': t0 - timedelta(minutes=5),
        })
        inc_with_res = insert(conn, 'service_incidents', {
            'console_id': console_a['id'], 'reservation_id': reservation_id, 'kind': 'agent_offline',
            'description': 'Agente A caiu durante reserva', 'started_at': t0 - timedelta(minutes=5),
        })
        inc_other_agent = insert(conn, 'service_incidents', {
            'console_id': console_b['id'], 'kind': 'agent_offline',
            'description': 'Agente B offline', 'started_at': t0 - timedelta(minutes=5),
        })

    # Agente A volta via heartbeat + worker tick
    t1 = t0 + timedelta(minutes=1)
    freeze(t1)
    resp = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token_a}'})
    assert resp.status_code == 200, resp.text
    worker.tick()

    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc_target['id'],))['resolved_at'] == t1
        for untouched in (inc_console_fail, inc_stream_fail, inc_other, inc_with_res, inc_other_agent):
            row = one(conn, 'select resolved_at, compensation_notes from service_incidents where id=%s', (untouched['id'],))
            assert row['resolved_at'] is None, f"Incidente {untouched['kind']} não deveria ter sido fechado"
            assert row['compensation_notes'] is None


def test_auto_close_skips_locked_incident_without_blocking_heartbeat(freeze):
    t0 = at(2, 9, 0)
    freeze(t0)
    token = 'tok-card551-lock'
    _, console = _make_real_agent_and_console('PS5-551L', 'PS5 551 Lock', token, t0,
                                              status='offline', agent_status='offline',
                                              last_heartbeat_at=t0 - timedelta(minutes=10))
    with tx() as conn:
        inc = insert(conn, 'service_incidents', {
            'console_id': console['id'], 'kind': 'agent_offline',
            'description': 'Agente travado para resolução manual', 'started_at': t0 - timedelta(minutes=5),
        })

    # Simula admin segurando FOR UPDATE no incidente durante um heartbeat concorrente
    dsn = os.environ['DATABASE_URL']
    with psycopg.connect(dsn, row_factory=dict_row) as locker:
        locker.execute('select id from service_incidents where id=%s for update', (inc['id'],))
        resp = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 200, resp.text
        locker.rollback()

    # Como estava travado, não foi alterado naquela tentativa; no próximo heartbeat fecha normalmente
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None

    t1 = t0 + timedelta(seconds=30)
    freeze(t1)
    resp2 = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token}'})
    assert resp2.status_code == 200, resp2.text
    with tx() as conn:
        row = one(conn, 'select resolved_at, compensation_notes from service_incidents where id=%s', (inc['id'],))
        assert row['resolved_at'] == t1
        assert row['compensation_notes']


def test_stale_cleanup_dry_run_apply_idempotent_and_cli(world, freeze, capsys):
    from scripts.close_stale_agent_offline_incidents import main as cli_main, run_cleanup

    t0 = at(2, 7, 30)
    freeze(t0)
    user = login(make_user('jog_551_stale'))
    res = reserve(user, world, 10)
    assert res.status_code == 201, res.text
    reservation_id = res.json()['id']

    t_now = at(2, 12, 0)
    freeze(t_now)

    # Console A: agente online com heartbeat recente após abertura do incidente -> ELEGÍVEL
    _, c_online = _make_real_agent_and_console('PS5-551S1', 'PS5 Stale 1', 'tok-stale-1', t_now,
                                               status='online', agent_status='online',
                                               last_heartbeat_at=t_now - timedelta(seconds=15))
    # Console C: agente ainda offline -> IGNORADO
    _, c_offline = _make_real_agent_and_console('PS5-551S2', 'PS5 Stale 2', 'tok-stale-2', t_now,
                                                status='offline', agent_status='offline',
                                                last_heartbeat_at=t_now - timedelta(hours=3))
    # Console D: arquivado (deleted_at preenchido) -> IGNORADO por padrão, ELEGÍVEL com include_retired=True
    _, c_retired = _make_real_agent_and_console('PS5-551S3', 'PS5 Stale 3', 'tok-stale-3', t_now,
                                                status='disabled', agent_status='offline',
                                                last_heartbeat_at=t_now - timedelta(days=5),
                                                deleted_at=t_now - timedelta(days=2))

    with tx() as conn:
        # 1. Antigo agent_offline em console cujo agente voltou (elegível)
        inc_a = insert(conn, 'service_incidents', {
            'console_id': c_online['id'], 'kind': 'agent_offline',
            'description': 'Antigo agente online', 'started_at': t_now - timedelta(days=2),
        })
        # 2. Antigo agent_offline em console simulado que está online (elegível)
        inc_sim = insert(conn, 'service_incidents', {
            'console_id': world['console']['id'], 'kind': 'agent_offline',
            'description': 'Antigo simulado online', 'started_at': t_now - timedelta(days=1),
        })
        # 3. agent_offline em console ainda offline (não elegível)
        inc_off = insert(conn, 'service_incidents', {
            'console_id': c_offline['id'], 'kind': 'agent_offline',
            'description': 'Agente realmente fora do ar', 'started_at': t_now - timedelta(hours=4),
        })
        # 4. agent_offline vinculado a reserva (não elegível)
        inc_res = insert(conn, 'service_incidents', {
            'console_id': c_online['id'], 'reservation_id': reservation_id, 'kind': 'agent_offline',
            'description': 'Com reserva vinculada', 'started_at': t_now - timedelta(days=1),
        })
        # 5. Outro tipo (console_failure) no mesmo console online (nunca tocado)
        inc_other_kind = insert(conn, 'service_incidents', {
            'console_id': c_online['id'], 'kind': 'console_failure',
            'description': 'Falha de console', 'started_at': t_now - timedelta(days=1),
        })
        # 6. agent_offline em console arquivado (ignorado sem --include-retired)
        inc_ret = insert(conn, 'service_incidents', {
            'console_id': c_retired['id'], 'kind': 'agent_offline',
            'description': 'Console arquivado', 'started_at': t_now - timedelta(days=4),
        })

    dsn = os.environ['DATABASE_URL']

    # 1. CLI padrão (--dry-run) não altera o banco
    rc = cli_main(['--dsn', dsn, '--json'])
    assert rc == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload['dry_run'] is True
    assert dry_payload['eligible'] == 2
    assert dry_payload['closed'] == 0
    assert dry_payload['skipped'] == 3

    with tx() as conn:
        for inc in (inc_a, inc_sim, inc_off, inc_res, inc_other_kind, inc_ret):
            assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None

    # 2. --apply fecha apenas os 2 elegíveis com nota e preserva histórico
    rc_apply = cli_main(['--dsn', dsn, '--apply', '--json'])
    assert rc_apply == 0
    apply_payload = json.loads(capsys.readouterr().out)
    assert apply_payload['dry_run'] is False
    assert apply_payload['eligible'] == 2
    assert apply_payload['closed'] == 2
    assert apply_payload['skipped'] == 3

    with tx() as conn:
        row_a = one(conn, 'select * from service_incidents where id=%s', (inc_a['id'],))
        row_sim = one(conn, 'select * from service_incidents where id=%s', (inc_sim['id'],))
        assert row_a['resolved_at'] is not None and row_a['compensation'] == 'none'
        assert row_a['compensation_notes'] and 'saneamento' in row_a['compensation_notes'].lower()
        assert row_sim['resolved_at'] is not None and row_sim['compensation'] == 'none'
        assert row_sim['compensation_notes'] and 'saneamento' in row_sim['compensation_notes'].lower()

        # Auditoria registrada para cada incidente fechado
        assert len(all_(conn, "select id from audit_logs where action='incident.resolved' and record_id=%s",
                        (str(inc_a['id']),))) == 1
        assert len(all_(conn, "select id from audit_logs where action='incident.resolved' and record_id=%s",
                        (str(inc_sim['id']),))) == 1

        # Não elegíveis continuam abertos
        for inc in (inc_off, inc_res, inc_other_kind, inc_ret):
            assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None

    # 3. Segunda execução de --apply é totalmente idempotente
    again = run_cleanup(dsn, apply=True, now=t_now)
    assert again['eligible'] == 0
    assert again['closed'] == 0
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc_a['id'],))['resolved_at'] == row_a['resolved_at']
        assert len(all_(conn, "select id from audit_logs where action='incident.resolved' and record_id=%s",
                        (str(inc_a['id']),))) == 1

    # 4. --include-retired fecha apenas o do console arquivado, preservando offline/reserva/console_failure
    retired_res = run_cleanup(dsn, apply=True, include_retired=True, now=t_now)
    assert retired_res['eligible'] == 1
    assert retired_res['closed'] == 1
    with tx() as conn:
        row_ret = one(conn, 'select resolved_at, compensation_notes from service_incidents where id=%s', (inc_ret['id'],))
        assert row_ret['resolved_at'] is not None
        assert row_ret['compensation_notes'] and 'arquivado' in row_ret['compensation_notes'].lower()
        for inc in (inc_off, inc_res, inc_other_kind):
            assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None


def test_heartbeat_and_worker_survive_incident_close_failure(freeze, caplog):
    """ALTA 1: erro de banco no fechamento do incidente não pode derrubar o heartbeat nem console_health."""
    t0 = at(2, 10, 0)
    freeze(t0)
    token = 'tok-card551-fail-close'
    ag, console = _make_real_agent_and_console('PS5-551F', 'PS5 551 Fail', token, t0,
                                               status='offline', agent_status='offline',
                                               last_heartbeat_at=t0 - timedelta(minutes=10))
    with tx() as conn:
        inc = insert(conn, 'service_incidents', {
            'console_id': console['id'], 'kind': 'agent_offline',
            'description': 'Falha simulada no UPDATE', 'started_at': t0 - timedelta(minutes=5),
        })
        # Trigger temporário força erro no UPDATE de service_incidents (prova real no PostgreSQL)
        conn.execute("""
            create or replace function public._card551_fail_incident_update() returns trigger
            language plpgsql as $$
            begin
                raise exception 'erro simulado ao encerrar incidente';
            end $$;
            drop trigger if exists _card551_fail_update on public.service_incidents;
            create trigger _card551_fail_update before update on public.service_incidents
            for each row execute function public._card551_fail_incident_update();
        """)

    try:
        # 1. Heartbeat segue 200 e atualiza last_heartbeat_at/status='online' mesmo com erro no fechamento
        t1 = t0 + timedelta(minutes=1)
        freeze(t1)
        resp = Api().post('/agents/heartbeat', json={'agent_version': '2.0.0', 'consoles': []},
                          headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 200, resp.text
        with tx() as conn:
            ag_after = one(conn, 'select status, last_heartbeat_at, agent_version from console_agents where id=%s',
                           (ag['id'],))
            assert ag_after['status'] == 'online'
            assert ag_after['last_heartbeat_at'] == t1
            assert ag_after['agent_version'] == '2.0.0'
            assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None

        # 2. Worker _console_health também sobrevive ao erro no fechamento e ainda marca o console online
        t2 = t1 + timedelta(seconds=15)
        freeze(t2)
        out = worker.tick()
        assert not out.get('console_health_error')
        with tx() as conn:
            assert one(conn, 'select status from consoles where id=%s', (console['id'],))['status'] == 'online'
            assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] is None
    finally:
        with tx() as conn:
            conn.execute('drop trigger if exists _card551_fail_update on public.service_incidents')
            conn.execute('drop function if exists public._card551_fail_incident_update()')

    # 3. Sem a falha injetada, próximo heartbeat fecha normalmente
    t3 = t2 + timedelta(seconds=15)
    freeze(t3)
    resp_ok = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token}'})
    assert resp_ok.status_code == 200, resp_ok.text
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc['id'],))['resolved_at'] == t3


def test_manual_agent_offline_incident_is_never_auto_closed(freeze):
    """MEDIA 1: incidente agent_offline criado manualmente pelo admin (created_by != NULL) não fecha sozinho."""
    from scripts.close_stale_agent_offline_incidents import run_cleanup

    t0 = at(2, 11, 0)
    freeze(t0)
    token = 'tok-card551-manual'
    _, console = _make_real_agent_and_console('PS5-551M', 'PS5 551 Manual', token, t0,
                                              status='offline', agent_status='offline',
                                              last_heartbeat_at=t0 - timedelta(minutes=10))
    op_api, _ = admin_api('op_card551_manual', 'operator')
    created = op_api.post('/admin/incidents', json={
        'console_id': str(console['id']),
        'kind': 'agent_offline',
        'description': 'Investigando quedas intermitentes no PC do agente.',
    })
    assert created.status_code == 201, created.text
    manual_id = created.json()['id']

    with tx() as conn:
        auto_inc = insert(conn, 'service_incidents', {
            'console_id': console['id'], 'kind': 'agent_offline',
            'description': 'Console PS5-551M sem comunicação: Sem heartbeat do ConsoleAgent',
            'started_at': t0 - timedelta(minutes=5),
        })

    # 1. Heartbeat + worker fecham apenas o automático, nunca o manual
    t1 = t0 + timedelta(minutes=1)
    freeze(t1)
    resp = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 200, resp.text
    worker.tick()

    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (auto_inc['id'],))['resolved_at'] == t1
        manual_row = one(conn, 'select resolved_at, compensation_notes, created_by from service_incidents where id=%s',
                         (manual_id,))
        assert manual_row['created_by'] is not None
        assert manual_row['resolved_at'] is None
        assert manual_row['compensation_notes'] is None

    # 2. Rotina CLI (--dry-run e --apply) também ignora o manual com motivo explícito
    dsn = os.environ['DATABASE_URL']
    dry = run_cleanup(dsn, apply=False, now=t1 + timedelta(seconds=10))
    assert dry['eligible'] == 0
    assert any(item['id'] == manual_id and item['reason_code'] == 'manual_incident' for item in dry['skipped_items'])

    applied = run_cleanup(dsn, apply=True, include_retired=True, now=t1 + timedelta(seconds=10))
    assert applied['closed'] == 0
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (manual_id,))['resolved_at'] is None


def test_agent_binding_uses_connection_config_and_cli_reports_locked_skipped(freeze):
    """BAIXA 3 e BAIXA 4: usa cfg.agent_id (alinhado ao worker) e CLI reporta locked_skipped sob contenção."""
    from scripts.close_stale_agent_offline_incidents import run_cleanup

    t0 = at(2, 13, 0)
    freeze(t0)
    token_old = 'tok-card551-old-ag'
    ag_old, console = _make_real_agent_and_console('PS5-551B3', 'PS5 551 B3', token_old, t0,
                                                   status='offline', agent_status='offline',
                                                   last_heartbeat_at=t0 - timedelta(minutes=10))
    # Simula console reconfigurado para simulated (cfg.agent_id = NULL) mas mantendo consoles.agent_id legado
    with tx() as conn:
        conn.execute("""update console_connection_configs
                           set method='simulated', agent_id=null
                         where console_id=%s""", (console['id'],))
        inc_b3 = insert(conn, 'service_incidents', {
            'console_id': console['id'], 'kind': 'agent_offline',
            'description': 'Incidente após troca de configuração',
            'started_at': t0 - timedelta(minutes=5),
        })

    # Heartbeat do agente antigo (não vinculado em cfg.agent_id) NÃO fecha o incidente
    t1 = t0 + timedelta(minutes=1)
    freeze(t1)
    resp = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token_old}'})
    assert resp.status_code == 200, resp.text
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc_b3['id'],))['resolved_at'] is None

    # BAIXA 4: CLI --apply reporta locked_skipped quando uma linha está travada por outro processo
    dsn = os.environ['DATABASE_URL']
    _, c_lock = _make_real_agent_and_console('PS5-551B4', 'PS5 551 B4', 'tok-card551-b4', t1,
                                             status='online', agent_status='online',
                                             last_heartbeat_at=t1 - timedelta(seconds=10))
    with tx() as conn:
        inc_b4 = insert(conn, 'service_incidents', {
            'console_id': c_lock['id'], 'kind': 'agent_offline',
            'description': 'Incidente travado durante CLI apply',
            'started_at': t1 - timedelta(hours=1),
        })

    with psycopg.connect(dsn, row_factory=dict_row) as locker:
        locker.execute('select id from service_incidents where id=%s for update', (inc_b4['id'],))
        res_locked = run_cleanup(dsn, apply=True, now=t1)
        locker.rollback()

    assert res_locked['locked_skipped'] == 1
    assert res_locked['closed'] == 0
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc_b4['id'],))['resolved_at'] is None


def test_heartbeat_does_not_close_disabled_console_incident(freeze):
    """Revisor A B3: console disabled não tem incidente fechado automaticamente pelo heartbeat."""
    t0 = at(2, 14, 0)
    freeze(t0)
    token = 'tok-card551-disabled'
    _, c_disabled = _make_real_agent_and_console('PS5-551D', 'PS5 551 Disabled', token, t0,
                                                 status='disabled', agent_status='offline',
                                                 last_heartbeat_at=t0 - timedelta(minutes=10))
    with tx() as conn:
        inc_dis = insert(conn, 'service_incidents', {
            'console_id': c_disabled['id'], 'kind': 'agent_offline',
            'description': 'Console desativado', 'started_at': t0 - timedelta(hours=1),
        })

    t1 = t0 + timedelta(minutes=1)
    freeze(t1)
    resp = Api().post('/agents/heartbeat', json={'consoles': []}, headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 200, resp.text
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (inc_dis['id'],))['resolved_at'] is None

