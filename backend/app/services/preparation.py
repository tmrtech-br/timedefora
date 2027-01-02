"""Preparação do console antes da sessão (acordar o console e garantir o jogo da reserva aberto).

Regras:
- Só prepara com o console LIVRE (sem sessão ativa de outro jogador) — nunca atrapalha quem está jogando.
- Janela: a partir de `setup_minutes` (mínimo 1 min) antes do início.
- Falha definitiva se o adaptador não suporta a preparação, ou se o console não ficar pronto até a
  tolerância após o início (PREP_GRACE; maior na rota PSN, onde acordar o console do repouso leva minutos).
  Nesse caso a sessão NÃO começa: reserva → "Em resolução" (o cliente não perde tempo), incidente
  automático, cliente e equipe (operador/admin) notificados.
- O tempo do cliente só começa a contar quando o console fica pronto: se a preparação termina depois do
  início, o fim da reserva é empurrado pelo atraso (limitado pela próxima reserva do console).
- Resposta "simulada" de um agente real não conta como console pronto.
"""
from __future__ import annotations

import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from numbers import Real

from psycopg.errors import ExclusionViolation, LockNotAvailable
from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import insert, tx
from ..core.errors import AppError
from ..gamebridge import AdapterError, get_adapter
from . import agent_audit, agent_capacity, console_power, maintenance, notifications, scheduling, profile_guard
from .consoles import console_ref
from .settings_store import get_settings

log = logging.getLogger('locaplay.preparation')
PREP_GRACE = timedelta(seconds=90)
# A preparação pode começar antes do horário. A espera do jogador pela PSN tem limite de três minutos após o início.
PREP_GRACE_PSN = timedelta(minutes=3)
PERMANENT = {'not_implemented', 'not_configured', 'unsupported_platform'}
# Estados que ocupam o console (mesmos da restrição reservations_no_overlap).
BLOCKING = ('pending_payment', 'confirmed', 'active')
CLOUD_PAUSED = 'PS5: abertura inconclusiva; tentativas automáticas suspensas'
BUSY_PUBLIC_ISSUE = 'O console está ocupado. Vamos tentar novamente.'


def public_issue(status: str, message: str | None) -> str | None:
    """Avisa falhas transitórias conhecidas sem divulgar detalhes internos."""
    if status != 'pending':
        return None
    # O histórico é diagnóstico; não deve substituir a etapa da tentativa atual.
    text = (message or '').casefold().split('última falha:', 1)[0]
    if ('há outro trabalho em andamento neste console' in text
            or 'ainda está ocupado liberando a sessão' in text
            or any(f'o {name} ainda não liberou a sessão' in text for name in ('ps4', 'ps5', 'console'))):
        return BUSY_PUBLIC_ISSUE
    if 'o console pode estar ocupado ou houve uma falha de conexão' in text:
        return 'O console não respondeu ou está ocupado. Vamos tentar novamente.'
    if 'o console demorou para responder' in text:
        return 'O serviço que controla o console demorou a responder. Vamos tentar novamente.'
    if 'não foi possível falar com o computador que controla o console' in text:
        return 'Não foi possível conectar ao serviço que controla o console. Vamos tentar novamente.'
    if 'prazo total de conexão psn esgotado' in text:
        return 'A conexão com o console demorou demais. Vamos tentar novamente.'
    if 'console não respondeu em ' in text or 'console não ligou após o comando de acordar' in text:
        return 'O console não respondeu. Vamos tentar novamente.'
    if 'inconclusivo: sem quadro atual do console' in text:
        return 'Não foi possível confirmar a imagem do console. Vamos tentar novamente.'
    return None


def public_previous_issue(status: str, message: str | None, *, stage: str | None = None) -> str | None:
    """Descreve somente falha anterior conhecida, sem expor a mensagem do agente."""
    if status != 'pending' or stage == 'media_video':
        return None
    parts = re.split(r'última falha:', message or '', maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not parts[0].strip().casefold().startswith('em andamento'):
        return None
    if re.search(r'(?:\b(?:re)?abrindo\s+(?:o jogo|["“])|abertura do jogo|jogo aberto)', parts[0], re.IGNORECASE):
        return None
    issue = public_issue('pending', parts[1])
    if not issue:
        return None
    cause = issue.removesuffix(' Vamos tentar novamente.')
    return f'A tentativa anterior falhou: {cause[0].lower() + cause[1:]} Tentando novamente.'


def cloud_pause_until(p, n):
    """Prazo persistido na trava existente; não confundir com tentativa em andamento."""
    if (p and (p.get('last_message') or '').startswith(CLOUD_PAUSED)
            and p.get('attempt_until') and p['attempt_until'] > n):
        return p['attempt_until']
    return None


def lead(conn) -> timedelta:
    """Quanto antes do início a preparação começa (acordar + abrir o jogo)."""
    st = get_settings(conn)
    if st.get('prewake_enabled', True):
        return timedelta(minutes=max(1, int(st.get('prep_lead_minutes', 5) or 0)))
    return timedelta(minutes=max(1, int(st.get('setup_minutes', 2) or 0)))


def grace(conn, console_id) -> timedelta:
    """Tolerância após o início para o console ficar pronto (a mais longa entre as conhecidas, na dúvida)."""
    row = conn.execute('select network_route from console_connection_configs where console_id=%s', (console_id,)).fetchone()
    return PREP_GRACE_PSN if not row or row['network_route'] == 'internet_psn' else PREP_GRACE


def deadline(conn, r: dict):
    return min(r['ends_at'], r['starts_at'] + grace(conn, r['console_id']))


def _cloud_pause_message(until: datetime | None = None) -> str:
    pause = (f'As tentativas automáticas estão suspensas até {timeutil.fmt(until)} (horário local). '
             'Aguarde esse horário antes de tentar novamente.' if until is not None
             else 'As tentativas automáticas estão suspensas. Aguarde a verificação da equipe.')
    return ('Não foi possível confirmar se o jogo abriu no PS5. '
            f'A equipe deve verificar a tela do console. {pause}')


def _public_cloud_pause_message(until: datetime | None = None) -> str:
    """Texto aprovado pelo dono (MEL-0070): pausa de segurança, horário local e botão que volta sozinho."""
    if until is None:
        return 'O console está em uma pausa de segurança. A equipe foi avisada.'
    return (f'O console está em uma pausa de segurança até {timeutil.fmt_time(until)}. '
            'Tentar antes desse horário não funciona. O botão volta sozinho.')


def public_message(message: str | None, *, retry_at: datetime | None = None) -> str:
    """Vocabulário fixo: nunca devolver OCR, endereço, identidade ou erro bruto."""
    text = (message or '').casefold()
    if not text:
        return ''
    if 'o console pode estar ocupado ou houve uma falha de conexão' in text:
        if text.startswith('prazo de preparação esgotado'):
            return 'O prazo para preparar o console terminou. A equipe foi avisada.'
        return 'O console pode estar ocupado ou houve uma falha de conexão. Estamos aguardando para tentar novamente.'
    if CLOUD_PAUSED.casefold() in text:
        return _public_cloud_pause_message(retry_at)
    if 'tela não reconhecida' in text or 'tela inicial não reconhecida' in text:
        return 'Não foi possível reconhecer a tela inicial do console. A equipe precisa verificar a tela inicial de Jogos.'
    if 'perfil' in text:
        return 'Não foi possível confirmar o perfil do console. A equipe precisa verificar.'
    if 'psn não encontrou' in text:
        return 'A PSN ainda não encontrou o console. A equipe precisa verificar a conexão.'
    if CLEANUP_BLOCKED.casefold() in text or 'limpeza confirmada' in text:
        if 'prazo' in text or 'esgotado' in text:
            return ('O preparo foi bloqueado pela limpeza pendente de uma operação anterior no console. '
                    'Seu tempo não foi consumido. A equipe foi avisada.')
        return 'Aguardando a limpeza segura da tentativa anterior no console.'
    if 'ocupado' in text:
        return ('O prazo para preparar o console terminou. A equipe foi avisada.'
                if 'prazo' in text or 'esgotado' in text
                else 'O console está ocupado. Vamos tentar novamente.')
    if 'prazo' in text or 'esgotado' in text:
        return 'O prazo para preparar o console terminou. A equipe foi avisada.'
    if 'conectando' in text or 'aguardando a imagem' in text:
        return 'Conectando ao console pelo Remote Play e aguardando a imagem.'
    return 'O console ainda não ficou pronto. A equipe foi avisada.'


CLEANUP_BLOCKED = 'Console aguardando o encerramento da sessão anterior (limpeza não confirmada pelo agente).'
# Logo após o fim de uma sessão a limpeza pendente é normal; só vira incidente se persistir.
CLEANUP_ALERT_AFTER = timedelta(seconds=60)


def alert_stuck_cleanups() -> None:
    """Avisa a equipe da limpeza presa mesmo sem preparo na fila. A chave por sessão evita repetir a cada ciclo."""
    with tx() as conn:
        stuck = conn.execute("""select s.id, c.code from game_sessions s join consoles c on c.id=s.console_id
                                where s.agent_cleanup_pending and s.ended_at<=%s""",
                             (timeutil.now() - CLEANUP_ALERT_AFTER,)).fetchall()
        for s in stuck:
            _alert_cleanup_blocked(conn, s['id'], s['code'], CLEANUP_BLOCKED)


def _alert_cleanup_blocked(conn, session_id, console_code: str, detail: str) -> None:
    notify_staff(conn, 'staff_incident', {
        'incidente': f"Console {console_code}: limpeza presa impede novos preparos",
        'detalhe': f"{detail} Confira o ConsoleAgent."},
        dedupe=f"cleanup_blocked:{session_id}", link='/admin/sessoes')


def _record_cleanup_blocked(conn, r: dict, p: dict, n, *, receipt_block=False) -> None:
    stuck = conn.execute("""select id from game_sessions where console_id in (select public.physical_console_ids(%s))
                            and agent_cleanup_pending and ended_at<=%s order by ended_at limit 1""",
                         (r['console_id'], n - CLEANUP_ALERT_AFTER)).fetchone()
    if p['status'] != 'pending' or (not stuck and not receipt_block):
        return
    conn.execute('update console_preparations set last_message=%s where id=%s', (CLEANUP_BLOCKED, p['id']))
    console = conn.execute('select code from consoles where id=%s', (r['console_id'],)).fetchone()
    alert_key = stuck['id'] if stuck else f"preparation:{p['id']}"
    _alert_cleanup_blocked(conn, alert_key, console['code'], f"Reserva {r['code']} aguardando. {CLEANUP_BLOCKED}")


def _record_agent_preparation_blocked(conn, r: dict, p: dict, error: AdapterError) -> None:
    """Alerta a reserva que precisa de suporte, sem confiar só na resposta do agente."""
    blocker = getattr(error, 'blocking_reservation_id', None)
    if not blocker:
        return
    old = conn.execute('''select prior.code, old.id, c.code console_code
        from console_preparations old join reservations prior on prior.id=old.reservation_id
        join consoles c on c.id=old.console_id
        where prior.id=%s and old.id<>%s
          and old.console_id in (select public.physical_console_ids(%s))
          and exists (select 1 from preparation_cleanup_receipts receipt
              where receipt.preparation_id=old.id and receipt.reservation_id=prior.id
                and receipt.console_id=old.console_id and receipt.generation is null
                and receipt.not_dispatched_at is null and receipt.unleased_confirmed_at is null)
        limit 1''', (blocker, p['id'], r['console_id'])).fetchone()
    if old:
        _alert_cleanup_blocked(conn, f"preparation:{old['id']}", old['console_code'],
            f"Reserva anterior {old['code']} requer resolução de suporte; reserva {r['code']} aguardando.")


def _timeout_message(p: dict) -> str:
    message = 'Prazo de preparação esgotado antes de o console ficar pronto.'
    if not int(p.get('attempts') or 0) and p['last_message'] != CLEANUP_BLOCKED:
        message += ' Nenhuma tentativa de preparo chegou ao agente no período.'
    return f"{message} Último andamento: {p['last_message']}" if p['last_message'] else message


def _start_clock(conn, r: dict, p: dict, ready_at) -> None:
    """Console pronto depois do início: empurra o fim da reserva pelo atraso, sem invadir a próxima reserva.

    Só compensa atraso do SISTEMA: a preparação precisa ter começado logo que possível (no início, ou no pagamento
    quando ele cai em cima do horário). Preparação que só começou quando o jogador chegou atrasado não estende nada.
    """
    late = ready_at - r['starts_at']
    if late <= timedelta(0):
        return
    due = max(r['starts_at'], r['confirmed_at'] or r['starts_at']) + timedelta(minutes=1)
    if p['created_at'] > due:
        return
    blocked = r['blocked_until'] + late
    cap = scheduling.push_queue_after(conn, r, blocked, retry_on_contention=True)
    if cap is not None:
        blocked = min(blocked, cap)
    ends = min(r['ends_at'] + late, blocked)
    if ends <= r['ends_at']:
        return
    conn.execute('update reservations set ends_at=%s, blocked_until=%s where id=%s', (ends, blocked, r['id']))
    log.info('reserva %s: console pronto %ss após o início; fim empurrado para %s',
             r['code'], int(late.total_seconds()), ends.isoformat())


def _row(conn, r, n) -> dict:
    p = conn.execute('select * from console_preparations where reservation_id=%s for update', (r['id'],)).fetchone()
    if p:
        return p
    # created_at pelo relógio do servidor da aplicação: marca quando a preparação começou (ver _start_clock).
    conn.execute('''insert into console_preparations(reservation_id, console_id, created_at, attempts)
                    select %s,%s,%s,coalesce(max(attempt),0) from preparation_cleanup_receipts
                    where reservation_id=%s on conflict (reservation_id) do nothing''',
                 (r['id'], r['console_id'], n, r['id']))
    log.info('preparo criado: reserva %s console %s (início %s, agora %s)', r['code'], r['console_id'],
             r['starts_at'].isoformat(), n.isoformat())
    p = conn.execute('select * from console_preparations where reservation_id=%s for update', (r['id'],)).fetchone()
    if p['attempts']:
        conn.execute('''insert into preparation_cleanup_cutovers(preparation_id,required_from,is_legacy)
                        values (%s,%s,false) on conflict (preparation_id) do nothing''',
                     (p['id'], p['attempts'] + 1))
    return p


# Preparo antigo sem prova de limpeza: continua ocupando o aparelho físico. Usado por quem prepara e pela tela
# "Agora" (apelidos: old=console_preparations, prior=reservations, cut=preparation_cleanup_cutovers).
CLEANUP_UNPROVEN = '''
          and (old.status='failed' or prior.status not in ('confirmed','active'))
          and not (old.status='ready' and exists (
              select 1 from game_sessions s where s.reservation_id=old.reservation_id))
          and ((cut.is_legacy is true and prior.status not in ('completed','cancelled','expired','refunded','no_show')
                and not exists (select 1 from preparation_legacy_resolutions lr
                    where lr.preparation_id=old.id and lr.reservation_id=old.reservation_id
                      and lr.console_id=old.console_id))
            or (select count(*) from preparation_cleanup_receipts c
               where c.preparation_id=old.id and c.reservation_id=old.reservation_id
                 and c.console_id=old.console_id and c.attempt between coalesce(cut.required_from,1) and old.attempts
                 and (c.confirmed_at is not null or c.not_dispatched_at is not null or c.unleased_confirmed_at is not null
                      or exists (select 1 from preparation_unleased_resolutions ur
                          where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt
                            and ur.reservation_id=c.reservation_id and ur.console_id=c.console_id)))
                    <> greatest(0, old.attempts-coalesce(cut.required_from,1)+1))'''


def _console_busy(conn, r) -> bool:
    return bool(conn.execute("""select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')
                                and reservation_id<>%s""", (r['console_id'], r['id'])).fetchone())


def _claim(conn, reservation_id, n):
    maintenance.lock(conn, shared=True)
    hint = conn.execute('select console_id, rescheduled_from from reservations where id=%s', (reservation_id,)).fetchone()
    if not hint:
        return 'failed'
    if hint['rescheduled_from']:
        from . import refund_obligations
        if refund_obligations.chain_blocked(conn, reservation_id):
            return 'pending'
        # Não esperar pelo console com a cadeia travada, evitando inversão com quem já o possui.
        if not conn.execute('select id from consoles where id=%s for update skip locked', (hint['console_id'],)).fetchone():
            return 'pending'
    else:
        conn.execute('select id from consoles where id=%s for update', (hint['console_id'],))
    r = conn.execute('select * from reservations where id=%s for update skip locked', (reservation_id,)).fetchone()
    if not r or r['console_id'] != hint['console_id']:
        return 'pending'
    if r['status'] == 'active':
        return 'ready'
    if r['status'] != 'confirmed':
        return 'failed'
    p = _row(conn, r, n)
    if p['status'] == 'pending' and n >= deadline(conn, r):
        _fail(conn, r, p, _timeout_message(p))
        return 'failed'
    from .psapp_flow import require_console_link
    try:
        require_console_link(conn, r['console_id'])
    except AppError as exc:
        if exc.code != 'psapp_incomplete':
            raise
        # BUG-0105: sem o vínculo do PlayStation App o preparo nunca roda; falhar já, com a causa, em vez de
        # deixar o cliente esperando o prazo inteiro e a equipe sem saber o motivo.
        if p['status'] == 'pending':
            _fail(conn, r, p, 'Vínculo do PlayStation App incompleto neste PS5. A equipe precisa concluir o '
                              'vínculo da conta PSN no cadastro do console antes de novas reservas.')
        return 'failed'
    if conn.execute('select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) '
                    'and agent_cleanup_pending limit 1', (r['console_id'],)).fetchone():
        _record_cleanup_blocked(conn, r, p, n)
        return 'pending'
    if conn.execute("""select 1 from console_diagnostic_runs where console_id in (select public.physical_console_ids(%s))
                       and status in ('running','cancelling') limit 1""", (r['console_id'],)).fetchone():
        return 'pending'
    if blocked_by_maintenance(conn, r):
        defer_for_maintenance(conn, r, n)
        return 'failed'
    ref = console_ref(conn, r['console_id'])
    if p['status'] == 'ready' and profile_guard.enabled(ref):
        check = p.get('profile_check')
        generation = check.get('generation') if isinstance(check, dict) else None
        if not profile_guard.valid_proof(check, ref.settings.get('profile_version'), generation, n):
            conn.execute("""update console_preparations set status='pending',profile_check=null,ready_at=null,
                            last_message='Prova de perfil vencida. Aguardando novo preparo seguro.' where id=%s""", (p['id'],))
            p = {**p, 'status': 'pending', 'profile_check': None}
    if p['status'] != 'pending':
        return p['status']
    if n < r['starts_at'] - lead(conn):
        return 'pending'
    if profile_guard.enabled(ref) and n < r['starts_at']:
        # F3A só aceita início até 30s depois da prova. Acordar/abrir antes consumiria
        # essa janela; o preparo protegido usa a tolerância PSN e o relógio já existente.
        return 'pending'
    limit = deadline(conn, r)
    if n >= limit:
        _fail(conn, r, p, _timeout_message(p))
        return 'failed'
    if _console_busy(conn, r):
        log.info('preparo aguardando: reserva %s, console ocupado por outra sessão', r['code'])
        return 'pending'
    # O fence HTTP expira; um preparo antigo sem recibo continua ocupando o
    # aparelho físico, inclusive quando não chegou a receber concessão.
    if conn.execute('''select 1 from console_preparations old
        join reservations prior on prior.id=old.reservation_id
        left join preparation_cleanup_cutovers cut on cut.preparation_id=old.id
        where old.console_id in (select public.physical_console_ids(%s))
          and old.id<>%s and old.attempts>0
          ''' + CLEANUP_UNPROVEN + ' limit 1',
        (r['console_id'], p['id'])).fetchone():
        _record_cleanup_blocked(conn, r, p, n, receipt_block=True)
        return 'pending'
    # Old failed attempts must also stop blocking SQL guards and other readers.
    # Cloud suspension is persisted in the same field and must survive failure.
    conn.execute('''update console_preparations set attempt_until=null
        where console_id in (select public.physical_console_ids(%s)) and status='failed'
          and attempt_until is not null and not
          (coalesce(last_message, '') like %s and attempt_until>clock_timestamp())''',
        (r['console_id'], CLOUD_PAUSED + '%'))
    in_flight = conn.execute("""
        select p.id, p.status, p.last_message, p.attempt_until from console_preparations p join reservations r on r.id=p.reservation_id
        where p.console_id in (select public.physical_console_ids(%s))
        and ((p.attempt_until > clock_timestamp() and (p.status='pending' or p.last_message like %s)) or (p.status='ready' and r.status in ('confirmed','active')
             and p.reservation_id<>%s)) limit 1
    """, (r['console_id'], CLOUD_PAUSED + '%', r['id'])).fetchone()
    if in_flight:
        paused_until = cloud_pause_until(in_flight, n)
        if paused_until and in_flight['id'] != p['id']:
            # Transfer the pause atomically: the physical runtime guard rejects
            # two simultaneous claims, even when one is a cloud suspension.
            conn.execute('update console_preparations set attempt_until=null where id=%s', (in_flight['id'],))
            conn.execute('update console_preparations set last_message=%s, attempt_until=%s where id=%s',
                         (in_flight['last_message'], paused_until, p['id']))
        return 'pending'
    from . import launch_scripts

    game = conn.execute('select id, slug, title from games where id=%s', (r['game_id'],)).fetchone() or {}
    try:
        payload = {**launch_scripts.game_payload(conn, r['console_id'], game), 'reservation_id': str(r['id']),
                   '_preparation_deadline': limit}
        if r.get('player_count', 1) == 2:
            from . import multiplayer
            payload['_multiplayer'] = multiplayer.prepare_guest_context(conn, r, ref)
    except AppError as exc:
        if r.get('player_count', 1) == 2 and exc.code in ('multiplayer_unavailable', 'multiplayer_invalid_guest',
                'multiplayer_guest_login', 'multiplayer_guest_owner', 'multiplayer_same_account',
                'multiplayer_guest_app', 'multiplayer_guest_primary', 'multiplayer_guest_in_use',
                'multiplayer_primary_required', 'not_found'):
            _fail(conn, r, p, 'Segundo assento indisponível; o tempo não começou.')
            return 'failed'
        if exc.code not in ('profile_not_approved', 'stale_profile_material'):
            raise
        conn.execute('update console_preparations set last_message=%s,attempt_until=null where id=%s',
                     (exc.message, p['id']))
        return 'pending'
    adapter = get_adapter(ref.method)
    # HTTPX has separate connect/read/write/pool timeouts. Budget both the
    # capability probe and prepare request, plus persistence. Keep at least
    # 90s for the agent observation; this is not the reservation deadline.
    timeout = getattr(adapter, 'timeout', 5.0)
    if (not isinstance(timeout, Real) or isinstance(timeout, bool)
            or not math.isfinite(timeout) or timeout <= 0):
        timeout = 5.0
    attempt_seconds = max(90.0, 8 * float(timeout) + 10)
    attempt = conn.execute("""
        update console_preparations set attempts=attempts+1,
            last_message=case when last_message like %s or last_message=%s then '' else last_message end,
            attempt_until=clock_timestamp() + make_interval(secs=>%s)
        where id=%s returning attempts
    """, (CLOUD_PAUSED + '%', CLEANUP_BLOCKED, attempt_seconds, p['id'])).fetchone()['attempts']
    conn.execute('''insert into preparation_cleanup_receipts
        (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id)
        values (%s,%s,%s,%s,(select agent_id from console_connection_configs where console_id=%s))''',
        (p['id'], r['id'], r['console_id'], attempt, r['console_id']))
    payload['_preparation_attempt'] = attempt
    if attempt == 1:
        agent_audit.record(conn, 'agent.prepare.requested', 'console_preparations', p['id'],
                           console_id=r['console_id'], slug=game.get('slug'), reservation_id=r['id'], once=True)
    return r, adapter, ref, payload, (p['id'], attempt)


def _finish(conn, r, p, adapter, res, error, n):
    # Mesma ordem da reserva: capacidade do PC antes da trava física do claim pronto.
    agent_id = agent_capacity.for_console(conn, r['console_id'])
    if agent_id:
        agent_capacity.lock_agent(conn, agent_id)
    limit = deadline(conn, r)
    ref = console_ref(conn, r['console_id'])
    data = res.data if error is None and isinstance(res.data, dict) else {}
    if (r.get('player_count', 1) == 2 and error is None and res.ok
            and (adapter.simulated or res.simulated or data.get('guest_seat_state') != 'active')):
        error = AdapterError('guest_seat_unconfirmed',
                             'O segundo controle não foi confirmado; o tempo não pode começar.')
    if data.get('cloud_binding_missing') is True:
        log.warning('preparo_ps5_sem_vinculo_cloud console_id=%s reserva=%s', r['console_id'], r['code'])
    if data.get('review_required') is True:
        from .catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
        conn.execute('''update game_launch_scripts set detection_approved_at=null,detection_approved_by=null,
                        detection_submitted_at=null,detection_notes=%s where console_id=%s and game_id=%s''',
                     ('Código divergente na abertura: refaça o reconhecimento e revise o vínculo.', r['console_id'], r['game_id']))
        _fail(conn, r, p, 'Código do jogo divergente; liberação bloqueada para revisão.', completed_attempt=True)
        return 'failed'
    if error is None and profile_guard.enabled(ref):
        check = res.data.get('profile_check') if isinstance(res.data, dict) else None
        generation = check.get('generation') if isinstance(check, dict) else None
        if (res.simulated or not ref.settings.get('profile_name_unique')
                or not profile_guard.valid_proof(check, ref.settings.get('profile_version'), generation, n)):
            error = AdapterError('profile_unconfirmed', 'Perfil divergente ou inconclusivo. Volte ao perfil cadastrado e refaça o preparo seguro.')
        elif res.ok:
            conn.execute('update console_preparations set profile_check=%s where id=%s', (Jsonb(check), p['id']))
    if error is None:
        if res.ok and (adapter.simulated or not res.simulated):
            if n >= limit:
                _fail(conn, r, p, _timeout_message(p), completed_attempt=True)
                return 'failed'
            conn.execute("""update console_preparations set status='ready', attempt_until=null,
                            simulated=%s, last_message=%s, ready_at=%s
                            where id=%s""", (adapter.simulated or res.simulated, res.message[:500], n, p['id']))
            agent_audit.record(conn, 'agent.prepare.ready', 'console_preparations', p['id'],
                               console_id=r['console_id'], reservation_id=r['id'], once=True)
            _start_clock(conn, r, p, n)
            return 'ready'
        msg, permanent = (res.message or 'Console não ficou pronto.'), False
        previous_error = (res.data or {}).get('previous_error')
        if previous_error:
            msg = f'{msg} Última falha: {previous_error}'
        if res.ok and res.simulated:
            msg, permanent = 'O agente respondeu de forma SIMULADA; um console real não pode ser liberado assim.', True
    else:
        msg, permanent = error.message, error.code in PERMANENT
        if error.code == 'preparation_cleanup_pending':
            _record_agent_preparation_blocked(conn, r, p, error)
    timed_out = n >= limit
    blocked = data.get('cloud_blocked_until')
    if (data.get('cloud_launch') and type(blocked) in (int, float) and math.isfinite(blocked)):
        try:
            until = datetime.fromtimestamp(blocked, timezone.utc)
        except (ValueError, OverflowError, OSError):
            until = None
        if until is not None and until > n:
            msg = f'{CLOUD_PAUSED}. {_cloud_pause_message(until)}'
            conn.execute('update console_preparations set last_message=%s, attempt_until=%s where id=%s',
                         (msg, until, p['id']))
            notify_staff(conn, 'staff_incident', {'incidente': 'Abertura cloud inconclusiva', 'detalhe': msg},
                         dedupe=f"cloud_preparation:{p['id']}:{until.isoformat()}", link='/admin/sessoes')
            cloud_rule = data.get('cloud_rule')
            repeated_fail = False
            if isinstance(cloud_rule, dict) and isinstance(cloud_rule.get('reason'), str) and cloud_rule['reason'].strip():
                reason = cloud_rule['reason'].strip()[:100]
                rule = str(cloud_rule.get('rule') or '').strip()[:200]
                prior = conn.execute(
                    'select count(*) c from ps5_cloud_incidents where preparation_id=%s and reason=%s and rule=%s',
                    (p['id'], reason, rule)).fetchone()['c']
                repeated_fail = (prior + 1) >= 3
                outcome = 'failed' if (timed_out or repeated_fail) else 'paused'
                insert(conn, 'ps5_cloud_incidents', {
                    'preparation_id': p['id'],
                    'reservation_id': r['id'],
                    'console_id': r['console_id'],
                    'game_id': r['game_id'],
                    'reason': reason,
                    'rule': rule,
                    'attempt': max(1, int(p.get('attempts') or 1)),
                    'outcome': outcome,
                    'created_at': n,
                })
                if repeated_fail and not timed_out:
                    fail_msg = f'Abertura cloud falhou após 3 recusas repetidas ({reason}' + (f': {rule}' if rule else '') + ').'
                    _fail(conn, r, p, fail_msg, completed_attempt=False)
                    return 'failed'
            if timed_out:
                _fail(conn, r, p, _timeout_message({**p, 'last_message': msg}), completed_attempt=False)
                return 'failed'
            return 'pending'
    if permanent or timed_out:
        _fail(conn, r, p, _timeout_message({**p, 'last_message': msg}) if timed_out else msg, completed_attempt=True)
        return 'failed'
    conn.execute('update console_preparations set last_message=%s, attempt_until=null where id=%s', (msg[:500], p['id']))
    return 'pending'


_ALREADY_READY = object()


def ensure_now(reservation_id) -> str:
    from . import operational_leases
    with tx() as conn:
        hint = conn.execute('select console_id from reservations where id=%s', (reservation_id,)).fetchone()
    if not hint:
        return 'failed'

    def recover():
        # Cada recuperação é independente: falha em uma não deve impedir as demais.
        for fn, kwargs in (
            (operational_leases.recover_preparations, {}),
            (operational_leases.recover_unleased_preparations, {}),
            (operational_leases.recover_orphans, {'waiting_reservation_id': reservation_id}),
        ):
            try:
                fn(hint['console_id'], **kwargs)
            except Exception:
                log.warning('Falha isolada ao recuperar limpeza de preparo.')

    recover()
    state = None
    try:
        state = _ensure_now(reservation_id)
        return 'ready' if state is _ALREADY_READY else state
    finally:
        # Card 485: console já pronto não teve tentativa nenhuma desde a recuperação acima.
        if state is not _ALREADY_READY:
            recover()


def _ensure_now(reservation_id) -> str:
    """Prepara o console sem manter uma transação aberta durante a chamada ao agente."""
    try:
        with tx() as conn:
            claim = _claim(conn, reservation_id, timeutil.now())
    except ExclusionViolation:
        # Outro cadastro ganhou o claim físico entre a leitura e a escrita.
        return 'pending'
    if isinstance(claim, str):
        return _ALREADY_READY if claim == 'ready' else claim
    original, adapter, ref, payload, attempt = claim
    try:
        return _execute_attempt(reservation_id, original, adapter, ref, payload, attempt)
    finally:
        # Release only our fence, including unexpected exceptions. A persisted
        # cloud pause or a newer attempt belongs to a different lifecycle.
        # Sem trava a soltar, não escrever: o UPDATE vazio numa linha pronta dispara o gatilho do aparelho
        # físico, que pede o console com o preparo preso (ordem inversa de quem prepara) → deadlock.
        with tx() as conn:
            conn.execute('''update console_preparations set attempt_until=null
                where id=%s and attempts=%s and attempt_until is not null and not
                  (coalesce(last_message, '') like %s and attempt_until>clock_timestamp())''',
                (*attempt, CLOUD_PAUSED + '%'))


def _execute_attempt(reservation_id, original, adapter, ref, payload, attempt):
    res = error = None
    try:
        payload = dict(payload)
        limit = payload.pop('_preparation_deadline', None)
        if limit is not None:
            payload['preparation_remaining_seconds'] = max(0.0, (limit - timeutil.now()).total_seconds())
        res = adapter.prepare_console(ref, payload)
        profile_guard.require_prepared(adapter, ref, res)
    except AdapterError as exc:
        error = exc

    # Só uma prova local explícita de que o POST não foi tentado permite
    # dispensar o recibo. Timeout durante/depois do POST permanece pendente.
    if (getattr(adapter, 'simulated', False) is True or
            getattr(ref, '_preparation_unsubmitted', False) is True):
        with tx() as conn:
            conn.execute('''update preparation_cleanup_receipts set not_dispatched_at=clock_timestamp()
                where preparation_id=%s and attempt=%s and generation is null and confirmed_at is null
                  and unleased_confirmed_at is null''', attempt)
    if hasattr(ref, '_preparation_unsubmitted'):
        del ref._preparation_unsubmitted

    retry_until = time.monotonic() + 5
    while time.monotonic() < retry_until:
        try:
            result = _persist_attempt(reservation_id, original, adapter, ref, attempt, res, error,
                                      payload.get('_multiplayer'))
            if result == 'discarded':
                if not profile_guard.enabled(ref):
                    console_power.standby_after_cancel(original['console_id'], reservation_id)
                return 'failed'
            if result is not None:
                return result
        except LockNotAvailable:
            pass
        time.sleep(0.05)
    return 'pending'


def _persist_attempt(reservation_id, original, adapter, ref, attempt, res, error, private_multiplayer=None):
    with tx() as conn:
        conn.execute("set local lock_timeout='500ms'")
        maintenance.lock(conn, shared=True)
        conn.execute('select id from consoles where id=%s for update', (original['console_id'],))
        r = conn.execute('select * from reservations where id=%s for update skip locked', (reservation_id,)).fetchone()
        if not r:
            return None
        p = conn.execute('select * from console_preparations where reservation_id=%s for update',
                         (reservation_id,)).fetchone()
        if not p or (p['id'], p['attempts']) != attempt:
            return 'pending'
        guest_context_valid = True
        if r.get('player_count', 1) == 2:
            from . import multiplayer
            try:
                guest_context_valid = (private_multiplayer is not None
                    and multiplayer.prepare_guest_context(conn, r, ref) == private_multiplayer)
            except AppError:
                guest_context_valid = False
        elif private_multiplayer is not None:
            guest_context_valid = False
        if (not guest_context_valid or r['status'] != 'confirmed' or p['status'] != 'pending'
                or any(r[key] != original[key] for key in ('console_id', 'game_id', 'starts_at'))
                or console_ref(conn, r['console_id']) != ref):
            conn.execute('update console_preparations set attempt_until=null where id=%s', (p['id'],))
            agent_audit.record(conn, 'agent.prepare.discarded', 'console_preparations', p['id'],
                               console_id=original['console_id'], reservation_id=reservation_id, once=True)
            return 'discarded'
        n = timeutil.now()
        if blocked_by_maintenance(conn, r):
            conn.execute('update console_preparations set attempt_until=null where id=%s', (p['id'],))
            defer_for_maintenance(conn, r, n)
            agent_audit.record(conn, 'agent.prepare.discarded', 'console_preparations', p['id'],
                               console_id=original['console_id'], reservation_id=reservation_id, once=True)
            return 'discarded'
        return _finish(conn, r, p, adapter, res, error, n)


def expire_due(conn, reservation_id, n) -> bool:
    """A sala pode encerrar a espera mesmo sem o worker ou sem resposta do agente."""
    r = conn.execute("""select * from reservations where id=%s and status='confirmed'
                        for update skip locked""", (reservation_id,)).fetchone()
    if not r or n < deadline(conn, r):
        return False
    p = _row(conn, r, n)
    if p['status'] != 'pending':
        return False
    _fail(conn, r, p, _timeout_message(p))
    return True


def refresh_due(reservation_id) -> None:
    """Tenta preparar uma reserva confirmada sem depender do próximo ciclo do worker."""
    n = timeutil.now()
    try:
        with tx() as conn:
            r = conn.execute("""
            select r.* from reservations r
            left join console_preparations p on p.reservation_id=r.id
            where r.id=%s and r.status='confirmed' and r.starts_at <= %s
              and (r.ends_at > %s or p.status='pending')
              and (p.id is null or (p.status='pending' and p.updated_at <= %s))
              and not exists (
                  select 1 from reservations earlier
                  where earlier.console_id=r.console_id and earlier.starts_at < r.starts_at
                    and earlier.status='confirmed'
                    and (earlier.blocked_until > %s or exists (
                        select 1 from console_preparations ep
                        where ep.reservation_id=earlier.id and ep.status='pending'
                    ))
              )
            """, (reservation_id, n + lead(conn), n, n - timedelta(seconds=3), n)).fetchone()
        if r:
            ensure_now(r['id'])
    except Exception:
        log.exception('Falha ao adiantar a preparação da reserva %s', reservation_id)


def blocked_by_maintenance(conn, r: dict) -> bool:
    return maintenance.status(conn)['state'] == 'active' and maintenance.intersects(
        maintenance.booking_block(conn), r['starts_at'] - lead(conn), r['blocked_until'])


def defer_for_maintenance(conn, r: dict, n) -> None:
    note = ('A manutenção impediu a preparação do console. Seu tempo não foi consumido. ' +
            ('A equipe vai tratar a resolução da reserva.' if r.get('player_count', 1) == 2 else
             'A equipe vai remarcar ou reembolsar a reserva.'))
    conn.execute("""update reservations set status='needs_resolution', resolution_notes=%s,
                    resolution_maintenance_start=%s where id=%s""",
                 (note, maintenance.status(conn)['starts_at'], r['id']))
    conn.execute("""update console_preparations set status='failed', failed_at=%s, last_message=%s
                    where reservation_id=%s and status='pending'""", (n, note, r['id']))
    outcome = None
    if r.get('player_count', 1) == 2:
        from . import recovery
        outcome = recovery.refund_multiplayer_failure(conn, r)
    scheduling.recompute_queue(conn, r['console_id'])
    if not outcome or outcome.get('status') != 'free_cancelled':
        event = 'multiplayer_preparation_failed' if r.get('player_count', 1) == 2 else 'needs_resolution'
        notifications.notify(conn, str(r['user_id']), event, {'codigo': r['code']},
                             dedupe=f"needs_resolution:{r['id']}", link='/sessoes')


def _fail(conn, r: dict, p: dict, message: str, *, completed_attempt=False) -> None:
    n = timeutil.now()
    agent_audit.record(conn, 'agent.prepare.failed', 'console_preparations', p['id'],
                       console_id=r['console_id'], reservation_id=r['id'], once=True)
    info = conn.execute("""select c.code, c.name console_name, g.title, u.username from consoles c, games g, users u
                           where c.id=%s and g.id=%s and u.id=%s""", (r['console_id'], r['game_id'], r['user_id'])).fetchone() or {}
    inc = insert(conn, 'service_incidents', {
        'console_id': r['console_id'], 'reservation_id': r['id'], 'kind': 'console_failure',
        'description': f"Console {info.get('code', '?')} não ficou pronto para a reserva {r['code']} "
                       f"({info.get('title', '?')}, {info.get('username', '?')}): {message}"[:1000]})
    conn.execute("""update console_preparations set status='failed', failed_at=%s,
                    last_message=case when last_message like %s and attempt_until>%s then last_message else %s end,
                    incident_id=%s, attempt_until=case when last_message like %s and attempt_until>%s
                    then attempt_until else null end where id=%s""",
                 (n, CLOUD_PAUSED + '%', n, message[:500], inc['id'], CLOUD_PAUSED + '%', n, p['id']))
    resolution = (' Seu tempo não foi consumido: o reembolso será tratado pela equipe.'
                  if r.get('player_count', 1) == 2 else
                  ' Seu tempo não foi consumido: a equipe vai remarcar ou reembolsar a reserva.')
    conn.execute("""update reservations set status='needs_resolution', resolution_notes=%s where id=%s and status='confirmed'""",
                 (public_message(message) + resolution, r['id']))
    outcome = None
    if r.get('player_count', 1) == 2:
        from . import recovery
        outcome = recovery.refund_multiplayer_failure(conn, r)
    scheduling.recompute_queue(conn, r['console_id'])
    if not outcome or outcome.get('status') != 'free_cancelled':
        event = 'multiplayer_preparation_failed' if r.get('player_count', 1) == 2 else 'console_not_ready'
        notifications.notify(conn, str(r['user_id']), event,
                             {'jogo': info.get('title', ''), 'codigo': r['code'], 'console': info.get('console_name', '')},
                             dedupe=f"console_not_ready:{r['id']}", link='/suporte')
    notify_staff(conn, 'staff_incident', {'incidente': f"Console {info.get('code', '?')} não ficou pronto",
                                          'detalhe': f"Reserva {r['code']} · {info.get('title', '?')} · cliente {info.get('username', '?')} · {message}"},
                 dedupe=f"staff_incident:{inc['id']}", link='/admin/sessoes')
    log.warning('preparação falhou: reserva %s console %s: %s', r['code'], r['console_id'], message)


def notify_staff(conn, event: str, variables: dict, dedupe: str, link: str) -> None:
    """Notifica operadores e administradores ativos (sino do site + e-mail)."""
    staff = conn.execute("""select distinct u.id from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
                            join roles ro on ro.id=ra.role_id where ro.code in ('operator','admin','superadmin')
                              and u.status='active' and u.deleted_at is null""").fetchall()
    for s in staff:
        notifications.notify(conn, str(s['id']), event, variables, dedupe=f'{dedupe}:{s["id"]}', link=link)
