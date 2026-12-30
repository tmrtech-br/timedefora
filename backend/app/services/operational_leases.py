"""Exclusão operacional central. Nunca manter transação durante chamada ao agente.

Expiração exige limpeza, inclusive após queda. Só a geração confirmada pode
liberar suas chaves. O transporte PS5 continua fechado até a etapa 6.
"""
import json
import logging
import time
from datetime import timedelta

from psycopg.errors import LockNotAvailable
from ..core import security, timeutil
from ..core.context import actor_id_var
from psycopg.types.json import Jsonb
from ..core.db import one, table_exists, tx
from ..core.errors import conflict
from .settings_store import get_settings

TTL_SECONDS = 60
PREPARATION_EXPIRY_GRACE_SECONDS = 30
CAPABILITY = 'operational_lease_v1'
CLEANUP_ACTIONS = {'disconnect', 'stream/stop'}
PASSIVE_ACTIONS = {'health', 'discover-lan', 'metrics', 'stream/status', 'script/status', 'discover', 'preparation/status'}
log = logging.getLogger('locaplay.operational_leases')
_next_diagnostic_recovery = 0.0
_next_preparation_recovery = 0.0
_next_unleased_recovery = 0.0

# Metadado interno no armazenamento já usado pelo ledger; sem mudar o schema.
PREPARATION_KEY = '_operational_preparation:'
CLEANUP_INFLIGHT_KEY = '_operational_cleanup_inflight:'


def _bind_preparation(conn, lease, ref):
    reservation_id = ref.settings.get('_preparation_reservation_id')
    if not reservation_id:
        return
    if one(conn, 'select 1 from global_settings where key=%s',
           (CLEANUP_INFLIGHT_KEY + str(lease['generation']),)):
        raise _busy('operation_cleanup_pending')
    try:
        valid = one(conn, '''select p.id, p.attempts from console_preparations p join reservations r on r.id=p.reservation_id
            where r.id=%s and p.console_id=%s and r.status='confirmed' and p.status='pending'
              and r.ends_at>clock_timestamp() for update of r nowait''', (reservation_id, lease['console_id']))
    except LockNotAvailable:
        raise _busy('operation_cleanup_pending') from None
    if not valid or lease['diagnostic_run_id'] is not None or lease['job_permission'] is not None:
        raise _busy()
    key = PREPARATION_KEY + str(lease['generation'])
    owner = one(conn, '''insert into global_settings(key,value) values (%s,%s)
        on conflict(key) do update set value=excluded.value
        where global_settings.value->>'reservation_id'=excluded.value->>'reservation_id'
        returning value''', (key, Jsonb({'reservation_id': str(reservation_id), 'attempts': valid['attempts']})))
    if not owner:
        raise _busy()
    attempt = ref.settings.get('_preparation_attempt')
    if attempt is not None:
        if type(attempt) is not int or attempt != valid['attempts']:
            raise _busy('operation_cleanup_pending')
        bound = one(conn, '''update preparation_cleanup_receipts
            set generation=%s,agent_id=%s,binding=%s
            where preparation_id=%s and reservation_id=%s and console_id=%s and attempt=%s
              and confirmed_at is null and not_dispatched_at is null and unleased_confirmed_at is null
              and (dispatch_agent_id is null or dispatch_agent_id=%s) and (generation is null or
                (generation=%s and agent_id=%s and binding=%s)) returning attempt''',
            (lease['generation'], lease['agent_id'], lease['binding'], valid['id'], reservation_id,
             lease['console_id'], attempt, lease['agent_id'], lease['generation'], lease['agent_id'], lease['binding']))
        if not bound:
            raise _busy('operation_cleanup_pending')


def _preparation_candidates(conn, console_id=None, generation=None, reservation_id=None):
    # Compatibilidade com concessões anteriores ao BUG-0079: só considerar as
    # expiradas e criadas durante esse preparo. O agente ainda exige a reserva
    # exata antes de cancelar trabalho; nunca inferir posse apenas pelo console.
    return conn.execute('''select l.*, p.reservation_id, p.attempts, p.id as preparation_id,
            coalesce(cut.required_from,1) as cleanup_required_from,
            coalesce(cut.is_legacy,false) as cleanup_is_legacy, meta.value as preparation_owner
        from operational_leases l
        left join global_settings meta on meta.key=%s || l.generation::text
        join console_preparations p on p.console_id=l.console_id and (
          meta.value->>'reservation_id'=p.reservation_id::text or
          (meta.key is null and l.expires_at<=clock_timestamp()
            and l.created_at between p.created_at and p.updated_at))
        left join preparation_cleanup_cutovers cut on cut.preparation_id=p.id
        join reservations r on r.id=p.reservation_id
        where l.released_at is null and l.diagnostic_run_id is null and l.job_permission is null
          and (%s::uuid is null or l.console_id in (select public.physical_console_ids(%s)))
          and (%s::bigint is null or l.generation=%s)
          and (%s::uuid is null or p.reservation_id=%s)
          and (p.status='failed' or r.status not in ('confirmed','active')
               or r.ends_at<=clock_timestamp()
               or l.expires_at<=clock_timestamp()-make_interval(secs=>%s))
        order by l.generation,p.created_at desc''',
        (PREPARATION_KEY, console_id, console_id, generation, generation, reservation_id, reservation_id,
         PREPARATION_EXPIRY_GRACE_SECONDS)).fetchall()


def cleanup_preparation(generation, reservation_id, *, standby=False):
    """Limpeza por geração e reserva, fora da transação e somente com recibo."""
    from .consoles import console_ref
    from ..gamebridge.registry import get_adapter
    from ..gamebridge.contract import AdapterError

    with tx() as conn:
        if not _ledger_exists(conn):
            return False
        candidates = _preparation_candidates(conn, generation=generation, reservation_id=reservation_id)
        if not candidates:
            return bool(one(conn, '''select 1 from preparation_cleanup_receipts c
                where generation=%s and reservation_id=%s and confirmed_at is not null
                  and not exists (select 1 from preparation_cleanup_receipts pending
                      where pending.generation=c.generation and pending.reservation_id=c.reservation_id
                        and pending.confirmed_at is null)''',
                (generation, reservation_id)))
        lease = candidates[0]
        bound = one(conn, '''select attempt from preparation_cleanup_receipts
            where generation=%s and reservation_id=%s and console_id=%s and agent_id=%s and binding=%s
              and confirmed_at is null order by attempt desc limit 1''',
            (generation, reservation_id, lease['console_id'], lease['agent_id'], lease['binding']))
        owner = lease.get('preparation_owner')
        if not bound and isinstance(owner, dict):
            attempt = owner.get('attempts')
            if (lease['cleanup_is_legacy'] and owner.get('reservation_id') == str(reservation_id) and type(attempt) is int
                    and 0 < attempt < lease['cleanup_required_from'] and attempt <= lease['attempts']):
                # A linha ainda não é prova: a confirmação exige o recibo autenticado
                # do agente, ligado à mesma geração, reserva e tentativa.
                conn.execute('''insert into preparation_cleanup_receipts
                    (preparation_id,reservation_id,console_id,attempt,generation,agent_id,binding)
                    values (%s,%s,%s,%s,%s,%s,%s) on conflict (preparation_id,attempt) do nothing''',
                    (lease['preparation_id'], reservation_id, lease['console_id'], attempt,
                     generation, lease['agent_id'], lease['binding']))
                bound = one(conn, '''select attempt from preparation_cleanup_receipts
                    where generation=%s and reservation_id=%s and console_id=%s and agent_id=%s and binding=%s
                      and attempt=%s and confirmed_at is null''',
                    (generation, reservation_id, lease['console_id'], lease['agent_id'], lease['binding'], attempt))
        if not bound:
            return False
        if one(conn, '''select 1 from game_sessions where console_id in
            (select public.physical_console_ids(%s)) and status in ('ready','active') limit 1''',
            (lease['console_id'],)):
            return False
        ref = console_ref(conn, lease['console_id'])
        ref.settings['central_exclusion_generation'] = lease['generation']
        ref.settings['_preparation_cleanup'] = True
        ref.settings['_preparation_cleanup_snapshot'] = {
            'reservation_id': str(reservation_id), 'attempts': bound['attempt']}
    try:
        result = get_adapter(ref.method).stop_preparation(ref, str(reservation_id), standby=standby)
    except AdapterError:
        log.warning('Limpeza de preparo pendente (geração=%s).', generation)
        return False
    data = getattr(result, 'data', None)
    return bool(result.ok is True and (not standby or data is None or data.get('standby', True)))


def cleanup_unleased_preparation(preparation_id, attempt, *, standby=False):
    """Confirma somente recibo autenticado do agente que recebeu a tentativa."""
    from .consoles import console_ref
    from ..gamebridge.registry import get_adapter
    from ..gamebridge.contract import AdapterError
    with tx() as conn:
        row = one(conn, '''select c.*, cfg.agent_id as current_agent_id,
            exists(select 1 from preparation_unleased_resolutions ur
                where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt) as manual_resolution
            from preparation_cleanup_receipts c
            left join console_preparations p on p.id=c.preparation_id and p.reservation_id=c.reservation_id
            join reservations r on r.id=c.reservation_id
            join console_connection_configs cfg on cfg.console_id=c.console_id
            where c.preparation_id=%s and c.attempt=%s and c.generation is null
              and c.not_dispatched_at is null and c.unleased_confirmed_at is null
              and c.dispatch_agent_id is not null and cfg.agent_id=c.dispatch_agent_id
              and (p.status='failed' or r.status not in ('confirmed','active') or r.ends_at<=clock_timestamp()
                   or exists (select 1 from preparation_unleased_resolutions ur
                       where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt))
              and not exists (select 1 from game_sessions s where s.status in ('ready','active')
                  and s.console_id in (select public.physical_console_ids(c.console_id)))''',
            (preparation_id, attempt))
        if not row:
            return False
        ref = console_ref(conn, row['console_id'])
        ref.settings['_preparation_unleased_cleanup'] = True
        ref.settings['_preparation_unleased_manual'] = row['manual_resolution']
        ref.settings['_preparation_cleanup_snapshot'] = {
            'reservation_id': str(row['reservation_id']), 'attempts': row['attempt']}
    try:
        result = get_adapter(ref.method).stop_preparation(ref, str(row['reservation_id']), standby=standby)
    except AdapterError:
        return False
    if result.ok is not True:
        return False
    if getattr(ref, '_preparation_unleased_manual_confirmed', False) is True:
        with tx() as conn:
            acknowledged = bool(one(conn, '''update preparation_unleased_resolutions set fence_resolved_at=clock_timestamp()
                where preparation_id=%s and attempt=%s and reservation_id=%s and console_id=%s
                returning attempt''', (row['preparation_id'], row['attempt'], row['reservation_id'], row['console_id'])))
            return acknowledged and not standby
    if getattr(ref, '_preparation_unleased_confirmed', False) is not True:
        return False
    with tx() as conn:
        updated = one(conn, '''update preparation_cleanup_receipts set unleased_confirmed_at=clock_timestamp()
            where preparation_id=%s and reservation_id=%s and console_id=%s and attempt=%s
              and dispatch_agent_id=%s and generation is null and not_dispatched_at is null
              and unleased_confirmed_at is null returning attempt''',
            (row['preparation_id'], row['reservation_id'], row['console_id'], row['attempt'], row['dispatch_agent_id']))
        confirmed = bool(updated or one(conn, '''select 1 from preparation_cleanup_receipts
            where preparation_id=%s and attempt=%s and dispatch_agent_id=%s and unleased_confirmed_at is not null''',
            (row['preparation_id'], row['attempt'], row['dispatch_agent_id'])))
        data = getattr(result, 'data', None)
        return bool(confirmed and (not standby or data is None or data.get('standby', True)))


def recover_unleased_preparations(console_id=None):
    global _next_unleased_recovery
    periodic = console_id is None
    if periodic and time.monotonic() < _next_unleased_recovery:
        return True
    if periodic:
        _next_unleased_recovery = time.monotonic() + 30
    with tx() as conn:
        rows = conn.execute('''select c.preparation_id,c.attempt from preparation_cleanup_receipts c
            left join console_preparations p on p.id=c.preparation_id
            join reservations r on r.id=c.reservation_id
            where c.generation is null and c.dispatch_agent_id is not null
              and c.not_dispatched_at is null and c.unleased_confirmed_at is null
              and not exists (select 1 from preparation_unleased_resolutions ur
                  where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt and ur.fence_resolved_at is not null)
              and (%s::uuid is null or c.console_id in (select public.physical_console_ids(%s)))
              and (p.status='failed' or r.status not in ('confirmed','active') or r.ends_at<=clock_timestamp()
                   or exists (select 1 from preparation_unleased_resolutions ur
                       where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt))
            order by c.requested_at desc, c.attempt desc''', (console_id, console_id)).fetchall()
    recovered = True
    for row in rows:
        try:
            if not cleanup_unleased_preparation(row['preparation_id'], row['attempt']):
                recovered = False
        except Exception:
            log.warning('Falha isolada na recuperação de preparo sem concessão.')
            recovered = False
    return recovered


def recover_preparations(console_id=None):
    """Varredura espaçada; chamadas por console recuperam imediatamente."""
    global _next_preparation_recovery
    periodic = console_id is None
    if periodic:
        if time.monotonic() < _next_preparation_recovery:
            return True
        _next_preparation_recovery = time.monotonic() + 30
    try:
        with tx() as conn:
            if not _ledger_exists(conn):
                return True
            pending = _preparation_candidates(conn, console_id)
        recovered = True
        for lease in pending:
            try:
                if not cleanup_preparation(lease['generation'], lease['reservation_id']):
                    recovered = False
            except Exception:
                # Referência/configuração inválida também é falha local à
                # concessão. Não registrar mensagem ou traceback do erro.
                log.warning('Falha isolada na recuperação de preparo (geração=%s).', lease['generation'])
                recovered = False
        return recovered
    except Exception:
        log.warning('Varredura de recuperação de preparo indisponível.')
        return False
    finally:
        if periodic:
            # Garantir intervalo mesmo quando a rede consumiu o prazo inicial.
            _next_preparation_recovery = time.monotonic() + 30


def cleanup_diagnostic(run_id):
    """Limpa apenas a geração do diagnóstico encerrado, inclusive se expirada.

    A rede fica fora da transação. O adapter continua sendo o único caminho
    de liberação: exige recibo correspondente e mantém o ledger se offline.
    """
    from .consoles import console_ref
    from ..gamebridge.registry import get_adapter
    from ..gamebridge.contract import AdapterError

    with tx() as conn:
        if not _ledger_exists(conn):
            return True
        lease = one(conn, '''select l.* from operational_leases l
            join console_diagnostic_runs d on d.id=l.diagnostic_run_id
            where d.id=%s and d.status in ('completed','failed','cancelled')
              and l.released_at is null''', (run_id,))
        if not lease:
            return True
        # Mesmo a limpeza de uma concessão expirada não pode revogar jogador.
        busy = one(conn, '''select 1 from game_sessions where console_id=%s and status in ('ready','active')
            union all select 1 from console_preparations p join reservations r on r.id=p.reservation_id
            where p.console_id=%s and p.status in ('pending','ready') and r.status in ('confirmed','active')
              and r.ends_at>clock_timestamp() and (p.status='ready' or p.attempt_until>clock_timestamp()) limit 1''',
            (lease['console_id'], lease['console_id']))
        if busy:
            return False
        ref = console_ref(conn, lease['console_id'])
        # Nunca usar a geração de um sucessor trazida por console_ref.
        ref.settings['central_exclusion_generation'] = lease['generation']
    try:
        return get_adapter(ref.method).disconnect(ref, diagnostic_only=True).ok is True
    except AdapterError:
        log.warning('Limpeza de diagnóstico pendente (geração=%s).', lease['generation'])
        return False


def recover_diagnostics(console_id=None):
    """Retoma recibos perdidos/limpeza após queda, sem liberar por tempo.

    O worker faz varredura periódica; um novo teste também tenta recuperar
    imediatamente o console solicitado. Diagnóstico em execução não é alvo.
    """
    global _next_diagnostic_recovery
    if console_id is None:
        if time.monotonic() < _next_diagnostic_recovery:
            return True
        _next_diagnostic_recovery = time.monotonic() + 30
    with tx() as conn:
        if not _ledger_exists(conn):
            return True
        pending = conn.execute('''select l.diagnostic_run_id from operational_leases l
            join console_diagnostic_runs d on d.id=l.diagnostic_run_id
            where l.released_at is null and d.status in ('completed','failed','cancelled')
              and (%s::uuid is null or l.console_id=%s) order by l.generation''',
            (console_id, console_id)).fetchall()
    recovered = True
    for lease in pending:
        if not cleanup_diagnostic(lease['diagnostic_run_id']):
            recovered = False
    return recovered


def _busy(code='operation_busy'):
    return conflict(code, 'Console ou conta ocupado; aguarde a limpeza confirmada da operação anterior.')


def recover_orphans(console_id=None, *, waiting_reservation_id=None):
    """Recupera leases expiradas sem dono ativo; só recibo do agente libera.

    A lease continua reservando os recursos durante a rede. idle_only nunca
    cancela job no agente, inclusive se o backend perdeu seu estado ao reiniciar.
    """
    from .consoles import console_ref
    from ..gamebridge.registry import get_adapter
    from ..gamebridge.contract import AdapterError

    with tx() as conn:
        if not _ledger_exists(conn):
            return True
        pending = conn.execute('''select l.* from operational_leases l
            where l.released_at is null and l.expires_at<=clock_timestamp()
              and (%s::uuid is null or l.console_id=%s)
              and not exists(select 1 from game_sessions s where s.console_id in
                (select public.physical_console_ids(l.console_id))
                and (s.status in ('ready','active') or s.agent_cleanup_pending))
              and not exists(select 1 from reservations r where r.console_id in
                (select public.physical_console_ids(l.console_id))
                and (r.status in ('confirmed','active')
                     or (r.status='pending_payment' and r.blocked_until>clock_timestamp()))
                and not coalesce((r.id=%s and r.status='confirmed' and r.confirmed_at>l.created_at
                    and l.job_permission='action:POST:/admin/consoles/{console_id}/launch-scripts/{game_id}/detect'),false))
              and not exists(select 1 from console_preparations p join reservations pr on pr.id=p.reservation_id
                where p.console_id in (select public.physical_console_ids(l.console_id))
                and (p.attempt_until>clock_timestamp()
                     or (p.status in ('pending','ready') and pr.status in ('confirmed','active')))
                and not coalesce((pr.id=%s and pr.status='confirmed' and pr.confirmed_at>l.created_at
                    and p.status='pending' and p.attempt_until is null
                    and l.job_permission='action:POST:/admin/consoles/{console_id}/launch-scripts/{game_id}/detect'),false))
              and not exists(select 1 from console_diagnostic_runs d where d.console_id in
                (select public.physical_console_ids(l.console_id)) and d.status='running')
            order by l.generation''', (console_id, console_id, waiting_reservation_id, waiting_reservation_id)).fetchall()
        targets = []
        for lease in pending:
            ref = console_ref(conn, lease['console_id'])
            ref.settings['central_exclusion_generation'] = lease['generation']
            targets.append((ref, _envelope(lease)))
    recovered = True
    for ref, grant in targets:
        try:
            log.info('Recuperando operação expirada e ociosa: geração=%s console=%s reserva_aguardando=%s',
                     grant['generation'], ref.console_id, waiting_reservation_id)
            # _call consome/valida o recibo e chama release(confirmed=True).
            # Console excluído fica 'unconfigured', mas o agente ainda guarda a concessão:
            # só o recibo dele libera, então a limpeza segue pelo adaptador do agente.
            method = 'remote_play_native' if ref.method == 'unconfigured' else ref.method
            cleanup = getattr(get_adapter(method), 'cleanup_idle_connection', None)
            if cleanup is None or cleanup(ref).ok is not True:
                recovered = False
        except AdapterError:
            recovered = False
            log.warning('Limpeza ociosa pendente (geração=%s).', grant['generation'])
    return recovered


def _ledger_exists(conn) -> bool:
    return table_exists(conn, 'operational_leases', lambda: bool(
        one(conn, "select to_regclass('public.operational_leases') ledger")['ledger']))


def _envelope(row):
    return {k: str(row[k]) if k in ('console_id', 'agent_id') else row[k]
            for k in ('generation', 'console_id', 'agent_id', 'binding', 'resources')} | {
                'expires_at': row['expires_at'].timestamp()}


def _require_scoped_preparation_cleanup(conn, lease, ref):
    """Não consumir a concessão do preparo sem o recibo vinculado à tentativa."""
    if not lease or ref.settings.get('_preparation_cleanup') is True:
        return
    pending = one(conn, '''select 1 from global_settings meta
        join console_preparations p on p.reservation_id::text=meta.value->>'reservation_id'
        where meta.key=%s and p.console_id=%s
          and not (p.status='ready' and exists (
              select 1 from game_sessions s where s.reservation_id=p.reservation_id))''',
        (PREPARATION_KEY + str(lease['generation']), lease['console_id']))
    if pending:
        raise _busy('operation_cleanup_pending')


def _mark_unscoped_cleanup(conn, lease, ref):
    if lease and lease['released_at'] is None and ref.settings.get('_preparation_cleanup') is not True:
        conn.execute('''insert into global_settings(key,value) values (%s,%s)
            on conflict(key) do nothing''',
            (CLEANUP_INFLIGHT_KEY + str(lease['generation']), Jsonb({'pending': True})))


def acquire(ref, *, cleanup=False, existing_only=False, renew_existing=True, bypass_gate=False):
    """Reserva/renova tudo atomicamente. Cleanup usa snapshot anterior, sem renovar.

    Identidades vêm do banco; campos do navegador/ref não elegem recursos.
    A serialização curta também cobre aliases em agentes/rotas diferentes.
    """
    with tx() as conn:
        enabled = get_settings(conn).get('ps5_psn_enabled') is True
        ledger = _ledger_exists(conn)
        if not ledger:
            if enabled:
                raise _busy('operation_storage_unavailable')
            return None
        conn.execute('select pg_advisory_xact_lock(680205)')
        expected = ref.settings.get('central_exclusion_generation')
        if cleanup and expected is not None:
            prior = one(conn, '''select * from operational_leases
                where console_id=%s and generation=%s''', (ref.console_id, expected))
            _require_scoped_preparation_cleanup(conn, prior, ref)
            _mark_unscoped_cleanup(conn, prior, ref)
            return _envelope(prior) if prior else None
        prior = one(conn, '''select *, expires_at>clock_timestamp() live from operational_leases
                            where console_id=%s and released_at is null for update''', (ref.console_id,))
        if cleanup:
            _require_scoped_preparation_cleanup(conn, prior, ref)
            _mark_unscoped_cleanup(conn, prior, ref)
            return _envelope(prior) if prior else None
        from . import mel0049_gate
        gate = mel0049_gate.gate_for_operation(conn, ref.console_id)
        gate_state = mel0049_gate.State(gate['state']) if gate else None
        # A concessão existente ainda passa pelas verificações de validade e
        # vínculo abaixo; a espera não pode deixá-la presa até expirar.
        normal_open = mel0049_gate.normal_open_allowed(gate)
        if not bypass_gate and not mel0049_gate.operation_allowed(gate_state, prior is not None) and not normal_open:
            raise _busy('operation_cleanup_pending')
        def gate_envelope(row):
            envelope = _envelope(row)
            if gate is not None:
                envelope['multiplayer_gate_generation'] = gate['generation']
                envelope['multiplayer_gate_interval_seconds'] = gate['interval_seconds']
                envelope['multiplayer_gate_retry_seconds'] = gate['retry_seconds']
            return envelope
        if existing_only and (not prior or not prior['live']):
            return None
        if not prior:
            if not enabled:
                return None
            if ref.settings.get('central_exclusion_enabled') is not True:
                raise _busy()
        row, resources, binding = _context(conn, ref)
        if prior:
            if prior['binding'] != binding:
                raise _busy()
            if not prior['live']:
                raise _busy('operation_cleanup_pending')
            if not renew_existing:
                return gate_envelope(prior)
            prior = _bind_diagnostic(conn, prior)
            _bind_preparation(conn, prior, ref)
            if ref.settings.get('central_exclusion_job_permission') and actor_id_var.get():
                conn.execute('update operational_leases set job_permission=%s,requested_by=%s where generation=%s',
                    (ref.settings['central_exclusion_job_permission'], actor_id_var.get(), prior['generation']))
            row = one(conn, '''update operational_leases set expires_at=clock_timestamp()+make_interval(secs=>%s)
                             where generation=%s returning *''', (TTL_SECONDS, prior['generation']))
            return gate_envelope(row)
        if conn.execute('select 1 from operational_lease_resources where resource=any(%s)', (resources,)).fetchone():
            raise _busy()
        row = one(conn, '''insert into operational_leases
            (console_id,agent_id,owner_user_id,binding,resources,expires_at,requested_by,job_permission)
            values (%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),%s,%s) returning *''',
            (ref.console_id, row['agent_id'], row['owner_user_id'], binding, resources, TTL_SECONDS,
             actor_id_var.get(), ref.settings.get('central_exclusion_job_permission')))
        row = _bind_diagnostic(conn, row)
        _bind_preparation(conn, row, ref)
        with conn.cursor() as cursor:
            cursor.executemany('insert into operational_lease_resources(resource,generation) values (%s,%s)',
                               [(key, row['generation']) for key in resources])
        conn.execute('''insert into global_settings(key,value) values ('_operational_active_leases',%s)
            on conflict(key) do update set value=global_settings.value || excluded.value''',
            (Jsonb({ref.console_id: row['generation']}),))
        return gate_envelope(row)


def _bind_diagnostic(conn, lease):
    if lease['diagnostic_run_id'] is None:
        diagnostic = one(conn, "select id from console_diagnostic_runs where console_id=%s and status='running'",
                         (lease['console_id'],))
        if diagnostic:
            return one(conn, 'update operational_leases set diagnostic_run_id=%s where generation=%s returning *',
                       (diagnostic['id'], lease['generation']))
    return lease


def release(grant, *, confirmed, preparation=None):
    if confirmed is not True or not grant:
        return False
    with tx() as conn:
        conn.execute('select pg_advisory_xact_lock(680205)')
        if preparation:
            proof = one(conn, '''select confirmed_at from preparation_cleanup_receipts
                where generation=%s and console_id=%s and agent_id=%s and binding=%s
                  and reservation_id=%s and attempt=%s for update''',
                (grant['generation'], grant['console_id'], grant['agent_id'], grant['binding'],
                 preparation['reservation_id'], preparation['attempts']))
            if not proof:
                return False
            if proof['confirmed_at'] is not None:
                return True
        row = one(conn, '''update operational_leases set released_at=clock_timestamp()
            where generation=%s and console_id=%s and agent_id=%s and binding=%s
              and released_at is null returning generation''',
            (grant['generation'], grant['console_id'], grant['agent_id'], grant['binding']))
        if not row:
            return False
        conn.execute('delete from global_settings where key=%s',
                     (CLEANUP_INFLIGHT_KEY + str(grant['generation']),))
        if preparation:
            conn.execute('''update preparation_cleanup_receipts set confirmed_at=clock_timestamp()
                where generation=%s and console_id=%s and agent_id=%s and binding=%s
                  and reservation_id=%s and attempt<=%s and confirmed_at is null''',
                (grant['generation'], grant['console_id'], grant['agent_id'], grant['binding'],
                 preparation['reservation_id'], preparation['attempts']))
        conn.execute('delete from operational_lease_resources where generation=%s', (grant['generation'],))
        # Card 511: console excluído só mantém o método enquanto há concessão a recuperar.
        conn.execute('''update console_connection_configs set method='unconfigured'
            where console_id=%s and exists(select 1 from consoles where id=%s and deleted_at is not null)
              and not exists(select 1 from operational_leases where console_id=%s and released_at is null)''',
            (grant['console_id'],) * 3)
        prep = one(conn, 'delete from global_settings where key=%s returning value',
                   (PREPARATION_KEY + str(grant['generation']),))
        fence = prep['value'] if prep else None
        if fence:
            # Recibo, liberação de recursos e fence do preparo são atômicos.
            # Uma tentativa posterior já reivindicada mantém sua própria trava.
            conn.execute('''update console_preparations set attempt_until=null
                where reservation_id=%s and console_id=%s and attempts=%s and attempt_until is not null''',
                (fence['reservation_id'], grant['console_id'], fence['attempts']))
        conn.execute("update global_settings set value=value-%s where key='_operational_active_leases'",
                     (grant['console_id'],))
        return True


def for_dispatch(ref, action):
    # Ausência do marcador = contrato anterior; nenhuma consulta/efeito novo.
    if 'central_exclusion_enabled' not in (ref.settings or {}) or action == 'discover-lan':
        return None
    if ref.settings.get('central_exclusion_enabled') is not True and not ref.settings.get('central_exclusion_generation'):
        return None
    if action in ('script/test', 'script/status'):
        recover_orphans(ref.console_id)
    # Read-only dispatch never creates or renews operational ownership.
    passive = action in PASSIVE_ACTIONS
    revoke = action == 'input/revoke'
    grant = acquire(ref, cleanup=action in CLEANUP_ACTIONS,
                    existing_only=passive or revoke, renew_existing=not (passive or revoke),
                    bypass_gate=passive or revoke)
    if grant:
        ref.settings['central_exclusion_generation'] = grant['generation']
    return grant


def _authorized_until(conn, lease, operation):
    """Banco decide prazo/posse. Estado do agente não substitui contrato nem permissão."""
    n = timeutil.now()
    if operation.get('session_id'):
        session = one(conn, '''select least(s.contract_ends_at,r.ends_at) until from game_sessions s
            join reservations r on r.id=s.reservation_id join users u on u.id=s.user_id
            where s.id=%s and s.console_id=%s and s.status in ('ready','active')
              and r.status in ('confirmed','active') and s.contract_ends_at>%s and r.ends_at>%s
              and u.status='active' and u.deleted_at is null''',
            (operation['session_id'], lease['console_id'], n, n))
        return session['until'] if session else None
    if operation.get('reservation_id'):
        prep = one(conn, '''select r.*, p.status preparation_status, p.attempt_until
            from console_preparations p join reservations r on r.id=p.reservation_id
            left join global_settings meta on meta.key=%s
            join users u on u.id=r.user_id where p.reservation_id=%s and p.console_id=%s
              and p.status in ('pending','ready') and r.status in ('confirmed','active') and r.ends_at>%s
              and (meta.key is null or meta.value->>'reservation_id'=r.id::text)
              and u.status='active' and u.deleted_at is null''',
            (PREPARATION_KEY + str(lease['generation']), operation['reservation_id'], lease['console_id'], n))
        if not prep:
            return None
        if prep['preparation_status'] == 'ready':
            return prep['ends_at']
        from .preparation import deadline
        until = deadline(conn, prep)
        # attempt_until é a trava de uma consulta HTTP, não o prazo do job
        # assíncrono. O agente autenticado pode continuar o job entre polls.
        if operation.get('job_running') is not True:
            if not prep['attempt_until'] or prep['attempt_until'] <= n:
                return None
            until = min(until, prep['attempt_until'])
        return until
    # Vincular à execução exata impede que cancelamento caia no caso genérico de job.
    diagnostic = one(conn, '''select id,requested_by,started_at from console_diagnostic_runs
        where console_id=%s and status='running' and started_at>%s
          and (%s::uuid is null or id=%s)''',
        (lease['console_id'], n-timedelta(minutes=20), lease['diagnostic_run_id'], lease['diagnostic_run_id']))
    from ..diagnostic_worker import _principal
    if diagnostic:
        _principal(conn, diagnostic['requested_by'], lease['console_id'])
        if lease['diagnostic_run_id'] is None:
            conn.execute('update operational_leases set diagnostic_run_id=%s where generation=%s',
                         (diagnostic['id'], lease['generation']))
        return diagnostic['started_at']+timedelta(minutes=20)
    if lease['diagnostic_run_id'] is not None:
        return None
    if operation.get('job_running') is True and lease['requested_by'] and lease['created_at']+timedelta(minutes=20)>n:
        if lease['job_permission']:
            _principal(conn, lease['requested_by'], lease['console_id'], staff_level='operator', permission=lease['job_permission'])
        else:
            _principal(conn, lease['requested_by'], lease['console_id'])
        return lease['created_at']+timedelta(minutes=20)
    return None


def renew_for_agent(agent_id, grant, operation):
    """Chamado a cada 10 s pelo watchdog autenticado; sem transação durante rede.

    Mantém a geração, revalida configuração/titular/conta e limita o TTL ao fim
    contratado. Ausência de autoridade ou concessão expirada nunca reabre posse.
    A chave desligada impede novas concessões; as autorizadas podem drenar.
    """
    from .consoles import console_ref
    with tx() as conn:
        lease = one(conn, '''select * from operational_leases where generation=%s and console_id=%s
            and agent_id=%s and binding=%s and released_at is null and expires_at>clock_timestamp()
            for update''', (grant['generation'], grant['console_id'], agent_id, grant['binding']))
        if not lease:
            raise _busy('operation_lease_rejected')
        ref = console_ref(conn, lease['console_id'])
        _, _, binding = _context(conn, ref)
        if binding != lease['binding']:
            raise _busy('operation_lease_rejected')
        until = _authorized_until(conn, lease, operation)
        if until is None or until <= timeutil.now():
            raise _busy('operation_not_authorized')
        renewed = one(conn, '''update operational_leases
            set expires_at=least(clock_timestamp()+make_interval(secs=>%s),%s) where generation=%s returning *''',
            (TTL_SECONDS, until, lease['generation']))
        return _envelope(renewed)


def _context(conn, ref):
    row = one(conn, '''select c.physical_device_id, c.owner_user_id, c.deleted_at,
                     cfg.agent_id, cfg.version, cfg.method, cfg.network_route, cfg.psn_account_id,
                     a.account_id, a.status account_status, a.owner_user_id account_owner,
                     a.agent_id account_agent, a.agent_action
                     from consoles c join console_connection_configs cfg on cfg.console_id=c.id
                     left join psn_accounts a on a.id=cfg.psn_account_id where c.id=%s''', (ref.console_id,))
    if not row or not row['agent_id'] or row['deleted_at']:
        raise _busy()
    context = [str(row[k]) for k in ('physical_device_id', 'agent_id', 'version', 'method',
                                    'network_route', 'psn_account_id')]
    if ref.settings.get('central_exclusion_context') != context:
        raise _busy()
    resources = ['physical:' + str(row['physical_device_id'])]
    accounts = conn.execute('''select distinct a.account_id from consoles c
        join console_connection_configs cfg on cfg.console_id=c.id
        join psn_accounts a on a.id=cfg.psn_account_id
        where c.physical_device_id=%s and c.deleted_at is null and a.account_id is not null''',
        (row['physical_device_id'],)).fetchall()
    for account in accounts:
        value = account['account_id']
        # Sony fornece decimal; normalizar zeros impede aliases textuais.
        canonical = str(int(value)) if value.isascii() and value.isdecimal() else value
        resources.append('sony:' + security.hmac_hex('sony-operational-account-v1', canonical))
    resources = sorted(set(resources))
    binding = security.hmac_hex('operational-binding-v1', json.dumps(
        [str(row[k]) for k in ('physical_device_id', 'owner_user_id', 'agent_id', 'version',
                              'method', 'network_route', 'psn_account_id')] + resources))
    if row['network_route'] == 'internet_psn' and (not row['account_id'] or row['account_status'] != 'linked'
            or row['account_owner'] != row['owner_user_id'] or row['account_agent'] != row['agent_id']
            or row['agent_action'] is not None):
        raise _busy()
    return row, resources, binding
