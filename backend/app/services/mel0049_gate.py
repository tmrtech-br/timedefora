"""Transições conservadoras para a liberação de um console PS5."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite


class State(StrEnum):
    READY = 'ready'
    OPENING = 'opening'
    ACTIVE = 'active'
    GUEST_ACTIVE = 'guest_active'
    WAITING = 'waiting'
    RETRY_WAIT = 'retry_wait'
    BLOCKED = 'blocked'


@dataclass(frozen=True)
class Gate:
    state: State = State.READY
    generation: int = 0
    attempts: int = 0
    closed_at: datetime | None = None
    opened_at: datetime | None = None
    retry_after: datetime | None = None


def storage_present(conn):
    """Compatibilidade antes da instalação da migração; não cria registros."""
    return bool(conn.execute("select to_regclass('public.multiplayer_session_gates') as gate").fetchone()['gate'])


def lock_for_sale(conn, console_ids):
    """Depois das linhas de console, serializa a venda com as transições do gate."""
    if not console_ids or not storage_present(conn):
        return
    conn.execute('''select g.physical_device_id from multiplayer_session_gates g
                    where g.physical_device_id in (select c.physical_device_id from consoles c where c.id=any(%s))
                    order by g.physical_device_id for share of g''', (list(console_ids),)).fetchall()


def sale_guard_sql():
    """Sem gate, preserva o solo; uma abertura ativa exige concessão viva."""
    return """not exists (select 1 from multiplayer_session_gates gate
        where gate.physical_device_id=c.physical_device_id and gate.state not in ('ready','waiting')
          and (gate.state <> 'active' or not exists (
              select 1 from operational_leases lease where lease.generation=gate.lease_generation
                and lease.agent_id=gate.agent_id and lease.released_at is null
                and lease.expires_at>clock_timestamp())))"""


def gate_for_operation(conn, console_id):
    """Bloqueia a linha enquanto a concessão operacional é decidida."""
    if not storage_present(conn):
        return None
    return conn.execute('''select g.state, g.generation, g.interval_seconds, g.retry_seconds,
                                 g.closed_at, g.retry_after, clock_timestamp() as now
                          from consoles c join multiplayer_session_gates g
                          on g.physical_device_id=c.physical_device_id
                          where c.id=%s for share of g''', (console_id,)).fetchone()


def state_for_operation(conn, console_id):
    row = gate_for_operation(conn, console_id)
    return State(row['state']) if row else None


def operation_allowed(state, has_prior_lease):
    if state in (State.BLOCKED, State.WAITING, State.RETRY_WAIT):
        return False
    if state in (State.OPENING, State.ACTIVE, State.GUEST_ACTIVE):
        return has_prior_lease is True
    return state in (None, State.READY)


def recovery_allowed(row):
    if not row or row['now'].tzinfo is None:
        return False
    if row['state'] == State.WAITING:
        return bool(row['closed_at'] and row['now'] >= row['closed_at'] + timedelta(seconds=row['interval_seconds']))
    if row['state'] == State.RETRY_WAIT:
        return bool(row['retry_after'] and row['now'] >= row['retry_after'])
    return False


def normal_open_allowed(row):
    """O intervalo permite tentar abertura; só o aceite muda o estado remoto."""
    return recovery_allowed(row)


def agent_restarted(conn, agent_id, boot_id):
    """Um boot diferente nunca assume posse de abertura ou sessão anterior."""
    if not storage_present(conn):
        return
    rows = conn.execute('''update multiplayer_session_gates set state='blocked', generation=generation+1,
                    retry_after=null, updated_at=clock_timestamp()
                    where agent_id=%s and agent_boot_id is distinct from %s
                      and state in ('active', 'opening', 'guest_active')
                    returning console_id, generation''', (agent_id, boot_id)).fetchall()
    if rows:
        from ..core.db import audit_event
        from .catalog import invalidate_after_commit
        for row in rows:
            audit_event(conn, 'console.multiplayer_gate_agent_restart', 'consoles', row['console_id'],
                        details={'generation': row['generation']})
        invalidate_after_commit(conn)


def begin(gate: Gate, now: datetime, interval_seconds: float = 10) -> Gate:
    if now.tzinfo is None or not isfinite(interval_seconds) or interval_seconds < 0:
        raise ValueError('Horário ou intervalo inválido')
    if gate.state == State.WAITING:
        if gate.closed_at is None or now < gate.closed_at + timedelta(seconds=interval_seconds):
            raise ValueError('Intervalo de fechamento ainda não cumprido')
        attempts = 1
    elif gate.state == State.RETRY_WAIT:
        if gate.retry_after is None or now < gate.retry_after:
            raise ValueError('Intervalo da nova tentativa ainda não cumprido')
        attempts = 2
    elif gate.state == State.READY:
        attempts = 1
    else:
        raise ValueError('Console indisponível para abertura')
    return replace(gate, state=State.OPENING, generation=gate.generation + 1,
                   attempts=attempts, retry_after=None)


def opened(gate: Gate, generation: int, now: datetime) -> Gate:
    if gate.state != State.OPENING or gate.generation != generation or now.tzinfo is None:
        raise ValueError('Resultado de abertura obsoleto')
    return replace(gate, state=State.ACTIVE, opened_at=now)


def failed(gate: Gate, generation: int, now: datetime, *, clean: bool, retry_seconds: float = 30) -> Gate:
    if (gate.state != State.OPENING or gate.generation != generation or now.tzinfo is None
            or not isfinite(retry_seconds) or retry_seconds <= 0):
        raise ValueError('Resultado de abertura inválido')
    if clean is True and gate.attempts == 1 and gate.closed_at is not None:
        return replace(gate, state=State.RETRY_WAIT, retry_after=now + timedelta(seconds=retry_seconds))
    return replace(gate, state=State.BLOCKED, retry_after=None)


def closed(gate: Gate, generation: int, now: datetime, *, clean: bool) -> Gate:
    if gate.state not in (State.ACTIVE, State.GUEST_ACTIVE) or gate.generation != generation or now.tzinfo is None:
        raise ValueError('Fechamento sem sessão ativa')
    return replace(gate, state=State.WAITING if clean is True else State.BLOCKED,
                   closed_at=now, attempts=0, retry_after=None)


def restarted(gate: Gate) -> Gate:
    if gate.state in (State.ACTIVE, State.OPENING, State.GUEST_ACTIVE):
        return replace(gate, state=State.BLOCKED, generation=gate.generation + 1, retry_after=None)
    return gate


def guest_begin(gate: Gate, generation: int, now: datetime) -> Gate:
    if gate.state != State.ACTIVE or gate.generation != generation or now.tzinfo is None:
        raise ValueError('Entrada do convidado não autorizada')
    return replace(gate, state=State.GUEST_ACTIVE)


def transition_locked(conn, console_id, operation, **kwargs):
    """Aplica uma transição sob trava da linha, na transação do chamador.

    A linha deve ter sido criada durante a habilitação autorizada. Ausência não
    equivale a liberação, pois pode representar armazenamento não preparado.
    """
    physical = conn.execute('select physical_device_id from consoles where id=%s for update',
                            (console_id,)).fetchone()
    if physical is None:
        raise ValueError('Console ausente')
    row = conn.execute('''select g.state, g.generation, g.attempts, g.closed_at, g.opened_at, g.retry_after,
                                 g.interval_seconds, g.retry_seconds,
                                 clock_timestamp() as now
                            from multiplayer_session_gates g
                            where g.physical_device_id=%s for update''',
                       (physical['physical_device_id'],)).fetchone()
    if row is None:
        raise ValueError('Trava persistente ausente')
    gate = Gate(state=State(row['state']), generation=row['generation'], attempts=row['attempts'],
                closed_at=row['closed_at'], opened_at=row['opened_at'], retry_after=row['retry_after'])
    functions = {'begin': begin, 'opened': opened, 'failed': failed, 'closed': closed, 'guest_begin': guest_begin}
    if operation == 'restarted':
        changed = restarted(gate)
    elif operation in functions:
        if operation == 'begin':
            kwargs['interval_seconds'] = row['interval_seconds']
        elif operation == 'failed':
            kwargs['retry_seconds'] = row['retry_seconds']
        changed = functions[operation](gate, now=row['now'], **kwargs)
    else:
        raise ValueError('Transição desconhecida')
    conn.execute('''update multiplayer_session_gates set state=%s, generation=%s, attempts=%s,
                    closed_at=%s, opened_at=%s, retry_after=%s, updated_at=clock_timestamp()
                    where physical_device_id=%s''',
                 (changed.state.value, changed.generation, changed.attempts, changed.closed_at,
                  changed.opened_at, changed.retry_after, physical['physical_device_id']))
    return changed


def agent_signal(agent_id, payload):
    """Aceita apenas sinais do agente vinculado à concessão e à geração do gate."""
    from ..core.db import audit_event, tx
    from ..core.errors import conflict
    from . import operational_leases
    from .consoles import console_ref

    with tx() as conn:
        conn.execute('select pg_advisory_xact_lock(680205)')
        lease = conn.execute('''select * from operational_leases where generation=%s and console_id=%s
              and agent_id=%s and binding=%s and released_at is null and expires_at>clock_timestamp()
              for update''', (payload['lease_generation'], payload['console_id'], agent_id,
                              payload['binding'])).fetchone()
        if not lease:
            raise conflict('operation_lease_rejected', 'Concessão do agente inválida ou expirada.')
        ref = console_ref(conn, lease['console_id'])
        _, _, binding = operational_leases._context(conn, ref)
        if binding != lease['binding']:
            raise conflict('operation_lease_rejected', 'Vínculo operacional alterado.')
        operation = payload['operation']
        physical = conn.execute('select physical_device_id from consoles where id=%s for update',
                                (lease['console_id'],)).fetchone()
        owner = conn.execute('''select generation, agent_id, lease_generation, agent_boot_id from multiplayer_session_gates
                                where physical_device_id=%s for update''',
                             (physical['physical_device_id'],)).fetchone() if physical else None
        if not owner or owner['generation'] != payload['gate_generation']:
            raise conflict('gate_generation_rejected', 'Geração da trava inválida.')
        if operation == 'begin':
            try:
                result = transition_locked(conn, lease['console_id'], 'begin')
            except ValueError:
                raise conflict('gate_transition_rejected', 'Abertura não autorizada pela trava.') from None
            conn.execute('''update multiplayer_session_gates set agent_id=%s, lease_generation=%s, agent_boot_id=%s
                            where physical_device_id=(select physical_device_id from consoles where id=%s)''',
                         (agent_id, lease['generation'], payload['agent_boot_id'], lease['console_id']))
        else:
            if (owner['agent_id'] != agent_id or owner['lease_generation'] != lease['generation']
                    or owner['agent_boot_id'] != payload['agent_boot_id']):
                raise conflict('gate_generation_rejected', 'Geração da trava inválida.')
            kwargs = {'generation': owner['generation']}
            if operation in ('closed', 'failed'):
                kwargs['clean'] = payload['clean'] is True
            try:
                result = transition_locked(conn, lease['console_id'], operation, **kwargs)
            except ValueError:
                raise conflict('gate_transition_rejected', 'Estado da trava não aceita o sinal.') from None
        audit_event(conn, 'console.multiplayer_gate_signal', 'consoles', lease['console_id'],
                    details={'operation': operation, 'state': result.state.value, 'generation': result.generation})
        from .catalog import invalidate_after_commit
        invalidate_after_commit(conn)
        return {'state': result.state.value, 'generation': result.generation}


def manual_release_locked(conn, console_id, reason):
    """Liberação administrativa atômica; chamador exige papel e fornece ator em tx."""
    from ..core.db import audit_event
    from ..core.errors import conflict

    reason = reason.strip() if isinstance(reason, str) else ''
    if not 10 <= len(reason) <= 500:
        raise ValueError('Informe justificativa de 10 a 500 caracteres')
    # Mesma trava das concessões: impede emitir uma enquanto a liberação é conferida.
    conn.execute('select pg_advisory_xact_lock(680205)')
    aliases = conn.execute('''select id from consoles
        where physical_device_id=(select physical_device_id from consoles where id=%s)
        order by id for update''', (console_id,)).fetchall()
    if not any(row['id'] == console_id for row in aliases):
        raise ValueError('Console ausente')
    ids = [row['id'] for row in aliases]
    if conn.execute("""select 1 from game_sessions where console_id=any(%s)
                       and status in ('ready','active') limit 1""", (ids,)).fetchone():
        raise conflict('active_session', 'Há sessão ativa no aparelho físico.')
    if conn.execute('''select 1 from operational_leases where console_id=any(%s)
                       and released_at is null limit 1''', (ids,)).fetchone():
        raise conflict('operation_cleanup_pending', 'A concessão anterior precisa ser resolvida.')
    row = conn.execute('''update multiplayer_session_gates set state='ready', generation=generation+1,
                          attempts=0, retry_after=null, updated_at=clock_timestamp()
                          where physical_device_id=(select physical_device_id from consoles where id=%s)
                            and state in ('blocked', 'opening', 'active', 'guest_active') returning generation''', (console_id,)).fetchone()
    if not row:
        raise conflict('gate_not_blocked', 'A trava não está aguardando resolução.')
    audit_event(conn, 'console.multiplayer_gate_released', 'consoles', console_id,
                reason=reason, details={'generation': row['generation']})
    return row['generation']


def enroll_locked(conn, console_id, reason):
    """Cadastra o aparelho em bloqueio; nunca habilita segundo assento ou venda."""
    from ..core.db import audit_event
    from ..core.errors import conflict

    reason = reason.strip() if isinstance(reason, str) else ''
    if not 10 <= len(reason) <= 500:
        raise ValueError('Informe justificativa de 10 a 500 caracteres')
    conn.execute('select pg_advisory_xact_lock(680205)')
    aliases = conn.execute('''select id,physical_device_id,owner_user_id from consoles
        where physical_device_id=(select physical_device_id from consoles where id=%s)
        order by id for update''', (console_id,)).fetchall()
    selected = next((row for row in aliases if row['id'] == console_id), None)
    if not selected:
        raise conflict('gate_console_invalid', 'Identidade física indisponível.')
    if any(row.get('owner_user_id') is not None for row in aliases):
        raise conflict('gate_owner_console', 'A trava não pode ser cadastrada em aparelho de proprietário.')
    ids = [row['id'] for row in aliases]
    if conn.execute("""select 1 from game_sessions where console_id=any(%s)
                       and status in ('ready','active') limit 1""", (ids,)).fetchone():
        raise conflict('active_session', 'Há sessão ativa no aparelho físico.')
    if conn.execute('''select 1 from operational_leases where console_id=any(%s)
                       and released_at is null limit 1''', (ids,)).fetchone():
        raise conflict('operation_cleanup_pending', 'A concessão anterior precisa ser resolvida.')
    row = conn.execute('''insert into multiplayer_session_gates(console_id,physical_device_id,state)
                          values (%s,%s,'blocked') on conflict do nothing returning generation''',
                       (console_id, selected['physical_device_id'])).fetchone()
    if not row:
        raise conflict('gate_already_enrolled', 'Aparelho já tem trava cadastrada.')
    audit_event(conn, 'console.multiplayer_gate_enrolled', 'consoles', console_id, reason=reason)
    return row['generation']
