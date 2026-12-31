"""Quedas de mídia: rede fora das transações; autoridade e crédito sob locks curtos."""
import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from time import monotonic as _probe_clock

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import insert, tx
from ..core.db_egress import observed
from ..core.idle_backoff import IdleBackoff
from ..gamebridge import AdapterError, get_adapter
from . import notifications
from .consoles import console_ref
from .settings_store import get_settings, use_worker_settings_cache

log = logging.getLogger('locaplay.console_reconnect')
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='console-status')
_pending = {}
_pending_lock = threading.Lock()
_probe_meta = {}
_processing = set()
_wake = threading.Event()
_worker_state = threading.local()
MAX_PENDING = 4
POLL_INTERVAL = 2.0
RECOVERY_POLL_INTERVAL = 1.0
IDLE_MAX_INTERVAL = 6.0  # sem sessões ativas; wake_status_worker() acorda no join
STATUS_QUERY_TIMEOUT = 5.0
FINAL_OBSERVATION_GRACE = STATUS_QUERY_TIMEOUT + POLL_INTERVAL
PLAYER_VIDEO_GRACE = timedelta(seconds=20)
SCREEN_CHECK_PENDING = ('checking', 'reopening')  # leitura de tela do PS5 ainda conferindo (card 470)


def _status_due_clause(prefix=''):
    return (f'({prefix}console_status_checked_at is null or {prefix}console_status_checked_at <= '
            f'case when {prefix}console_down_since is not null then %s else %s end)')


def _status_cutoffs(n):
    return (n - timedelta(seconds=RECOVERY_POLL_INTERVAL), n - timedelta(seconds=POLL_INTERVAL))


def lock_session(conn, session_id, *, skip_locked=False):
    """Mesma ordem de join: reserva, console, sessão. Worker nunca espera locks."""
    hint = conn.execute('select reservation_id, console_id from game_sessions where id=%s', (session_id,)).fetchone()
    if not hint:
        return None
    suffix = ' for update' + (' skip locked' if skip_locked else '')
    for table, key in [('reservations', hint['reservation_id']), ('consoles', hint['console_id'])]:
        if not conn.execute('select id from ' + table + ' where id=%s' + suffix, (key,)).fetchone():
            return None
    return conn.execute('select * from game_sessions where id=%s' + suffix, (session_id,)).fetchone()


def control_epoch(conn, session_id, *, server=False) -> int | None:
    """Geração de controle (card 428): cresce a cada entrada. O agente recusa reativar uma já revogada.

    `server=True` é a autoridade do próprio servidor (recuperação de perfil e encerramento), uma acima da
    entrada atual: a saída voluntária (que revoga a geração da entrada) não barra a recuperação, e o
    encerramento, no mesmo nível, barra qualquer recuperação atrasada.
    """
    row = conn.execute('select count(*) n from session_input_tokens where session_id=%s', (session_id,)).fetchone()
    n = (row or {}).get('n')   # sem geração o agente não cerca
    return None if n is None else n + server


def next_occupant(conn, s):
    r = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
    nxt = conn.execute("""select min(starts_at) starts_at from reservations where console_id in (select public.physical_console_ids(%s)) and id<>%s
        and status in ('pending_payment','confirmed','active') and starts_at >= %s
        and not (status='pending_payment' and hold_expires_at <= %s)""",
        (s['console_id'], r['id'], r['starts_at'], timeutil.now())).fetchone()['starts_at']
    tail = max(timedelta(0), r['blocked_until'] - r['ends_at'])
    return r, nxt, tail


def must_release(conn, s, n):
    if not s.get('console_down_since'):
        return False
    _, nxt, tail = next_occupant(conn, s)
    return bool(nxt and n >= nxt - tail)


def incident(conn, s):
    if not conn.execute("select 1 from service_incidents where reservation_id=%s and kind='stream_failure'",
                        (s['reservation_id'],)).fetchone():
        insert(conn, 'service_incidents', {'console_id': s['console_id'], 'reservation_id': s['reservation_id'],
            'kind': 'stream_failure', 'description': 'Queda do vídeo do console durante a sessão; tempo perdido a recuperar.'})
    notifications.notify(conn, str(s['user_id']), 'console_recovery', {},
        dedupe=f"console_recovery:{s['id']}", link=f"/sessoes/{s['reservation_id']}")


def close_on_end(conn, s, n, reason):
    down_since = s.get('console_down_since')
    if not down_since:
        return s
    lost = math.ceil(max(0, (min(n, s['contract_ends_at']) - down_since).total_seconds()))
    # O join abre a espera pelo primeiro quadro junto com a confirmação do agente.
    # Se o jogador sair durante essa espera, feche o intervalo sem somá-lo às quedas técnicas.
    # Com falta de vaga na placa registrada, a espera é nossa: o tempo todo fica com o cliente (card 449).
    if (reason == 'user_ended' and s['console_agent_video_at'] == down_since
            and s['first_connected_at'] in (None, down_since) and n < player_video_deadline(s)
            and not conn.execute('''select 1 from session_console_outages
                                    where session_id=%s and ended_at is not null limit 1''', (s['id'],)).fetchone()
            and not conn.execute('select 1 from session_capacity_video_outages where session_id=%s limit 1',
                                 (s['id'],)).fetchone()):
        lost = 0
    conn.execute('update session_console_outages set ended_at=%s where session_id=%s and ended_at is null', (n, s['id']))
    return conn.execute("""update game_sessions set console_down_since=null, console_reconnect_deadline=null, console_agent_video_at=null,
        uncredited_seconds=uncredited_seconds+%s where id=%s returning *""", (lost, s['id'])).fetchone()


def used_seconds(conn, s, n):
    if not s['first_connected_at']:
        return 0
    end = min(n, s['contract_ends_at'])
    lost = conn.execute("""select coalesce(sum(greatest(0, extract(epoch from
        (least(coalesce(ended_at,%s),%s)-greatest(started_at,%s))))),0) seconds
        from session_console_outages where session_id=%s""",
        (n, end, s['first_connected_at'], s['id'])).fetchone()['seconds']
    return max(0, int((end - s['first_connected_at']).total_seconds() - float(lost)))


WRONG_GAME_REASON = 'Jogo diferente do contratado no console, sem correção: falha da plataforma.'


def end_wrong_game(session_id):
    """Card 476: o agente provou outro jogo e não conseguiu corrigir. Encerra como falha e devolve o valor.

    Só a sessão ainda ativa entra aqui, sob os locks: repetição do status não gera segundo estorno.
    """
    from . import direct_test, owner_settlements, preparation, sessions
    with tx() as conn:
        s = lock_session(conn, session_id, skip_locked=True)
        if not s or s['status'] != 'active':
            return
        r = conn.execute('select r.code, g.title from reservations r join games g on g.id=r.game_id where r.id=%s',
                         (s['reservation_id'],)).fetchone()
        log.warning('event=console.wrong_game acao=encerrar')
        sessions._event(conn, s['id'], 'console_wrong_game', {})
        if not conn.execute("select 1 from service_incidents where reservation_id=%s and kind='stream_failure'",
                            (s['reservation_id'],)).fetchone():
            insert(conn, 'service_incidents', {'console_id': s['console_id'], 'reservation_id': s['reservation_id'],
                'kind': 'stream_failure', 'description': WRONG_GAME_REASON})
        sessions.end_session(conn, s, 'failure')
        refunded = direct_test.refund_failed_sale(conn, s['reservation_id'], reason=WRONG_GAME_REASON,
            problem='jogo errado no console', dedupe='wrong-game-refund')
        owner_settlements.refresh(conn, s['reservation_id'])
        notifications.notify(conn, str(s['user_id']), 'wrong_game_ended', {
            'jogo': r['title'], 'codigo': r['code'], 'devolucao': (
                'O estorno do valor pago já foi solicitado.' if refunded
                else 'Nossa equipe foi avisada e vai tratar a devolução.')},
            dedupe=f"wrong_game:{s['id']}", link=f"/sessoes/{s['reservation_id']}")
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Jogo errado no console: sessão encerrada',
            'detalhe': f"Reserva {r['code']} ({r['title']}): o jogo aberto não era o contratado e não foi possível "
                       f"corrigir. {'Estorno solicitado' if refunded else 'Sem estorno automático: conferir'}"},
            dedupe=f"wrong-game:{s['id']}", link='/admin/reservas')


def warn_title_unverified(session_id):
    """Presença PSN indisponível: a sessão segue como antes e a equipe é avisada uma vez."""
    from . import preparation, sessions
    with tx() as conn:
        if conn.execute("select 1 from session_events where session_id=%s and event_type='console_title_unverified'",
                        (session_id,)).fetchone():
            return
        s = lock_session(conn, session_id, skip_locked=True)
        if not s or s['status'] != 'active':
            return
        r = conn.execute('select code from reservations where id=%s', (s['reservation_id'],)).fetchone()
        sessions._event(conn, s['id'], 'console_title_unverified', {})
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Jogo não conferido após reconexão',
            'detalhe': f"Reserva {r['code']}: a presença PSN não respondeu; a sessão foi liberada sem conferir o jogo"},
            dedupe=f"title-unverified:{s['id']}", link='/admin/reservas')


def apply_console_status(session_id, data, observed_at):
    _apply_console(session_id, data, observed_at)
    # Card 449: depois das quedas do console, para nunca contar o mesmo trecho duas vezes.
    if (isinstance(data, dict) and isinstance(data.get('capacity_outages'), list)
            and data.get('session_id') == str(session_id)):
        from . import capacity_compensation
        capacity_compensation.apply(session_id, data['capacity_outages'], observed_at)


def _apply_console(session_id, data, observed_at):
    """Inclui quedas já recuperadas entre duas consultas, sem repetir crédito."""
    from . import profile_guard
    from .console_error_guard import report_inconclusive
    if isinstance(data, dict) and '_outage_source' in data:
        data = {key: value for key, value in data.items() if key != '_outage_source'}
    report_inconclusive(session_id, data)
    if isinstance(data, dict):
        if data.get('ps5_wrong_game') == str(session_id):
            end_wrong_game(session_id)
            return
        if data.get('ps5_title_unverified') is True and data.get('session_id') == str(session_id):
            warn_title_unverified(session_id)
    with tx() as conn:
        if (isinstance(data, dict) and data.get('session_id') == str(session_id)
                and data.get('session_active') is True and data.get('streaming') is True
                and data.get('media_readiness_v1') is True):
            from .spectator_authority import confirm_generation
            current = lock_session(conn, session_id, skip_locked=True)
            if current:
                confirm_generation(conn, current, data, observed_at)
        error_guard = get_settings(conn).get('console_error_guard_enabled') is True
        if error_guard:
            from .console_error_guard import billing_status
            s = lock_session(conn, session_id, skip_locked=True)
            if not s or not isinstance(data, dict) or data.get('session_id') != str(session_id) or data.get('session_active') is not True:
                return
            if s['status'] not in ('ready', 'active') or (s.get('console_observed_at') and observed_at <= s['console_observed_at']):
                return
            if s.get('profile_guard_enabled'):
                profile_guard.apply_status(conn, s, data, observed_at)
            evidence = data.get('console_error')
            if (isinstance(evidence, dict) and evidence.get('result') in ('erro_confirmado', 'ok', 'inconclusivo')
                    and isinstance(evidence.get('outages'), list)):
                apply_guarded_history(conn, s, evidence['outages'], observed_at,
                                      **screen_kwargs(data))
            multiplayer = False
            if data.get('guest_seat_state') in ('lost', 'active'):
                reservation = conn.execute('select player_count from reservations where id=%s',
                                           (s['reservation_id'],)).fetchone()
                multiplayer = bool(reservation and reservation['player_count'] == 2)
            since = s.get('console_down_since')
            if (multiplayer and since and isinstance(evidence, dict) and evidence.get('result') == 'erro_confirmado'
                    and not conn.execute('''select 1 from session_events where session_id=%s
                        and event_type='console_guard_error_during_outage' and details->>'since'=%s limit 1''',
                                         (session_id, since.isoformat())).fetchone()):
                from . import sessions
                sessions._event(conn, session_id, 'console_guard_error_during_outage', {'since': since.isoformat()})
            guest_recovery = bool(multiplayer and since and conn.execute('''select 1 from session_events ev
                where ev.session_id=%s and ev.event_type='console_disconnected'
                  and ev.details->>'since'=%s and ev.details->>'source'='guest'
                  and not exists (select 1 from session_events error where error.session_id=ev.session_id
                    and error.event_type='console_guard_error_during_outage'
                    and error.details->>'since'=ev.details->>'since' and error.id>ev.id)
                limit 1''', (session_id, since.isoformat())).fetchone())
            status = billing_status(data, session_id, multiplayer=multiplayer, guest_recovery=guest_recovery)
            if (status and multiplayer and data.get('guest_seat_state') == 'lost'
                    and not (isinstance(evidence, dict) and evidence.get('result') == 'erro_confirmado')):
                status = {**status, '_outage_source': 'guest'}
            if status is not None:
                _apply_status(session_id, status, observed_at, existing_conn=conn)
            return
        hint = conn.execute('select profile_guard_enabled from game_sessions where id=%s', (session_id,)).fetchone()
        if hint and hint['profile_guard_enabled']:
            s = lock_session(conn, session_id, skip_locked=True)
            if s and s['status'] in ('ready', 'active'):
                profile_guard.apply_status(conn, s, data, observed_at)
            return
    if not isinstance(data, dict) or data.get('session_active') is not True:
        return
    if data.get('session_id') and data['session_id'] != str(session_id):
        return
    history = data.get('outages')
    sequence = None
    if isinstance(history, list):
        with tx() as conn:
            seen = {r['agent_sequence'] for r in conn.execute('''select agent_sequence from session_console_outages
                where session_id=%s and ended_at is not null and agent_sequence is not null''', (session_id,)).fetchall()}
        screen = data.get('ps5_screen_recovery')
        for event in history:
            if not isinstance(event, dict):
                continue
            seq, start, end = event.get('sequence'), event.get('started_seconds_ago'), event.get('ended_seconds_ago')
            if type(seq) is not int or not 0 < seq < 2**63 or type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start <= 86400:
                continue
            if end is None:
                sequence = seq
                continue
            if seq in seen or type(end) not in (int, float) or not math.isfinite(end) or not 0 <= end <= start:
                continue
            completed_at = observed_at - timedelta(seconds=end)
            closed = {'session_active': True, 'streaming': False, 'seconds_without_video': start-end}
            # O intervalo já recuperado é aplicado inteiro sob os mesmos locks: outro worker
            # não pode enxergá-lo aberto e encerrar a sessão entre registrar e compensar.
            with tx() as conn:
                current = lock_session(conn, session_id, skip_locked=True)
                if not current:
                    return
                # Histórico já encerrado continua com a contabilidade original. Só a
                # queda que o jogador está aguardando ganha a espera do navegador.
                player_wait = bool(current['console_down_since'] and
                                   completed_at >= current['console_down_since'])
                # Tela ainda em conferência: a queda mais recente continua aberta, mesmo já encerrada no agente.
                if screen in SCREEN_CHECK_PENDING and event is history[-1]:
                    player_wait = True
                    closed['ps5_screen_recovery'] = screen
                if not current.get('console_agent_video_at') and not _apply_status(
                        session_id, closed, completed_at, sequence=seq, historical=True, existing_conn=conn):
                    return
                if not _apply_status(session_id, {**closed, 'streaming': True}, completed_at,
                                     sequence=seq, historical=True, existing_conn=conn, player_wait=player_wait):
                    return
    _apply_status(session_id, data, observed_at, sequence=sequence)


def _apply_status(session_id, data, observed_at, *, sequence=None, historical=False, existing_conn=None, player_wait=True):
    """Somente uma resposta de mídia válida pode iniciar a queda; erros de rede são desconhecidos."""
    from . import sessions
    if not isinstance(data, dict) or data.get('session_active') is not True or type(data.get('streaming')) is not bool:
        return True

    if data.get('session_id') and data['session_id'] != str(session_id):
        return True
    seconds = data.get('seconds_without_video')
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        return True
    with (tx() if existing_conn is None else nullcontext(existing_conn)) as conn:
        s = lock_session(conn, session_id, skip_locked=True)
        if not s:
            return False
        if s['status'] != 'active' or not s['first_connected_at']:
            return True
        if sequence is not None:
            known = conn.execute('select ended_at from session_console_outages where session_id=%s and agent_sequence=%s',
                                 (session_id, sequence)).fetchone()
            if known and known['ended_at'] is not None:
                return True
        if not historical and s['console_observed_at'] and observed_at <= s['console_observed_at']:
            return True
        if get_adapter(s['adapter_method']).simulated:
            return True
        conn.execute('update game_sessions set console_observed_at=greatest(console_observed_at,%s) where id=%s', (observed_at, s['id']))
        if data['streaming']:
            age = data.get('last_video_age_seconds', 0)
            if type(age) in (int, float) and math.isfinite(age) and 0 <= age <= 86400:
                last_video = max(s['first_connected_at'], observed_at - timedelta(seconds=age))
                conn.execute('update game_sessions set console_last_video_at=greatest(console_last_video_at,%s) where id=%s',
                             (last_video, s['id']))
        # Nova queda com o vídeo já confirmado, ainda em conferência: a anterior é creditada até aqui e a
        # nova ganha o próprio prazo. O relógio segue parado, sem intervalo entre as duas.
        if not data['streaming'] and s['console_down_since'] and not historical and _video_proved(conn, s):
            again = max(s['console_down_since'], observed_at - timedelta(seconds=min(seconds, 86400)))
            _credit_outage(conn, s, again)
            s = conn.execute('select * from game_sessions where id=%s', (s['id'],)).fetchone()
        if not data['streaming'] and not s['console_down_since']:
            start = max(s['first_connected_at'], s['contract_starts_at'], observed_at - timedelta(seconds=min(seconds, 86400)))
            # Um status atrasado não pode sobrepor uma queda já encerrada.
            previous = conn.execute('select max(ended_at) ended_at from session_console_outages where session_id=%s',
                                    (s['id'],)).fetchone()['ended_at']
            if previous:
                start = max(start, previous)
            if start > observed_at:
                return True
            deadline = start + timedelta(seconds=int(get_settings(conn)['console_reconnect_timeout_seconds']))
            conn.execute('insert into session_console_outages(session_id, started_at, agent_sequence) values (%s,%s,%s)', (s['id'], start, sequence))
            s = conn.execute('update game_sessions set console_down_since=%s, console_reconnect_deadline=%s where id=%s returning *',
                             (start, deadline, s['id'])).fetchone()
            log.info('event=console.recuperacao etapa=reconnecting')
            sessions._event(conn, s['id'], 'console_disconnected', {'since': start.isoformat(), 'deadline': deadline.isoformat(),
                'source': 'guest' if data.get('_outage_source') == 'guest' else 'console'})
            notifications.notify(conn, str(s['user_id']), 'console_reconnecting', {'prazo': timeutil.fmt_time(deadline)},
                dedupe=f"console_down:{s['id']}:{start.isoformat()}", link=f"/jogar/{s['id']}")
        if s['console_down_since'] and sequence is not None:
            conn.execute('''update session_console_outages set agent_sequence=%s where session_id=%s
                            and ended_at is null and agent_sequence is null''', (sequence, session_id))
        if s['console_down_since'] and data.get('reopening_game') is True:
            since = s['console_down_since'].isoformat()
            if not conn.execute('''select 1 from session_events where session_id=%s
                    and event_type='console_game_reopening' and details->>'since'=%s''', (session_id, since)).fetchone():
                sessions._event(conn, session_id, 'console_game_reopening', {'since': since})
        if s['console_down_since']:
            _track_screen_check(conn, s, data, historical)
            if not data['streaming'] and s.get('console_agent_video_at'):
                s = conn.execute('update game_sessions set console_agent_video_at=null where id=%s returning *',
                                 (s['id'],)).fetchone()
            if ((not s.get('console_agent_video_at') and (observed_at > s['console_reconnect_deadline'] or
                    (not data['streaming'] and observed_at == s['console_reconnect_deadline']))) or
                    (not historical and must_release(conn, s, observed_at) and not _video_proved(conn, s))):
                _log_end(s, 'agent_down' if not data['streaming'] else 'late_recovery', observed_at)
                sessions.end_session(conn, s, 'failure')
                return True
            if data['streaming']:
                if not player_wait:
                    _credit_outage(conn, s, observed_at)
                else:
                    if not s.get('console_agent_video_at'):
                        s = conn.execute('''update game_sessions set console_agent_video_at=%s,
                            console_video_generation=console_video_generation+1 where id=%s returning *''',
                            (observed_at, s['id'])).fetchone()
                        log.info('event=console.recuperacao etapa=player_connecting duracao_ms=%d',
                                 round(max(0, (observed_at - s['console_down_since']).total_seconds()) * 1000))
                    finish_player_recovery(conn, s, observed_at)
        return True


def finish_player_recovery(conn, s, n, *, confirmed=False):
    """Chamador detém locks de reserva/console/sessão; crédito único por queda."""
    if not s['console_down_since'] or not s.get('console_agent_video_at'):
        return False
    check = _screen_check(conn, s)
    pending = bool(check and check['details']['pending'])
    if _video_proved(conn, s, check):
        # O navegador já mostrou o vídeo: só faltava a conferência (ou o teto dela).
        if pending and n < _screen_hold_limit(conn, s):
            return False
        _credit_outage(conn, s, n)
        _log_connected(s, n)
        return True
    if must_release(conn, s, n):
        from . import sessions
        sessions.end_session(conn, s, 'failure')
        return False
    # Sem video-ready o relógio continua parado; nada de crédito automático.
    deadline = player_video_deadline(s)
    if confirmed and n <= deadline:
        if pending and n < _screen_hold_limit(conn, s):
            _save_screen_check(conn, check, video_generation=s['console_video_generation'])
            return False
        _credit_outage(conn, s, n)
        _log_connected(s, n)
        return True
    if n >= deadline:
        from . import sessions
        sessions.end_session(conn, s, 'failure')
    return False


def _log_connected(s, n):
    log.info('event=console.recuperacao etapa=connected duracao_ms=%d',
             round(max(0, (n - s['console_down_since']).total_seconds()) * 1000))


def _screen_check(conn, s):
    """Conferência de tela da queda aberta, se o agente informou alguma."""
    row = conn.execute('''select id, details from session_events where session_id=%s
        and event_type='console_screen_check' and details->>'since'=%s''',
        (s['id'], s['console_down_since'].isoformat())).fetchone()
    return row if row and 'details' in row else None


def _save_screen_check(conn, check, **changes):
    conn.execute('update session_events set details=%s where id=%s',
                 (Jsonb({**check['details'], **changes}), check['id']))


def _track_screen_check(conn, s, data, historical):
    """Sem o campo (leitura desligada, PS4) nada é gravado e a queda segue a regra de sempre."""
    from . import sessions
    pending = data.get('ps5_screen_recovery') in SCREEN_CHECK_PENDING
    if historical and not pending:   # histórico reconstruído não afirma que a conferência acabou
        return
    check = _screen_check(conn, s)
    if not check:
        if pending:
            sessions._event(conn, s['id'], 'console_screen_check',
                            {'since': s['console_down_since'].isoformat(), 'pending': True})
    elif check['details']['pending'] != pending:
        _save_screen_check(conn, check, pending=pending)


def _video_proved(conn, s, check=None):
    """video-ready desta geração já chegou e ficou aguardando a conferência da tela."""
    if not s.get('console_agent_video_at'):
        return False
    check = check or _screen_check(conn, s)
    return bool(check and check['details'].get('video_generation') == s['console_video_generation'])


def _screen_hold_limit(conn, s):
    """Teto da espera: os prazos que já existiam (reconexão do vídeo e próxima reserva)."""
    _, nxt, tail = next_occupant(conn, s)
    deadline = player_video_deadline(s)
    return min(deadline, nxt - tail) if nxt else deadline


def player_video_deadline(s):
    """Prazo de reconexão já existente; a imagem que volta no fim dele ainda tem a folga do navegador."""
    return max(s['console_reconnect_deadline'], s['console_agent_video_at'] + PLAYER_VIDEO_GRACE)


def _credit_outage(conn, s, observed_at, *, outage_id=None, bump_video=True, notify=True):
    from . import sessions
    duration = math.ceil(max(0, (observed_at - s['console_down_since']).total_seconds()))
    r, nxt, tail = next_occupant(conn, s)
    credit = duration
    if nxt:
        credit = min(credit, max(0, math.floor((nxt - r['blocked_until']).total_seconds())))
    # Holds vencidos não ocupam a agenda, mas ainda participam da constraint de exclusão.
    from . import agent_capacity, scheduling
    agent_id = agent_capacity.for_console(conn, s['console_id'])
    if agent_id is not None:
        agent_capacity.lock_agent(conn, agent_id)
    scheduling.expire_stale_holds(conn, console_ids=[s['console_id']])
    unavailable = scheduling._busy(conn, s['console_id'], r['blocked_until'],
                                   r['blocked_until'] + timedelta(seconds=credit), r['id'])
    for start, end in unavailable:
        if end > r['blocked_until']:
            credit = min(credit, max(0, math.floor((start - r['blocked_until']).total_seconds())))
    # Não gera crédito financeiro por espera que já estava fora do contrato.
    uncredited = min(duration-credit, math.ceil(max(0,
        (s['contract_ends_at'] - s['console_down_since']).total_seconds())))
    delta = timedelta(seconds=credit)
    conn.execute('update reservations set ends_at=ends_at+%s, blocked_until=blocked_until+%s where id=%s',
                 (delta, delta, r['id']))
    conn.execute('update session_input_tokens set expires_at=expires_at+%s where session_id=%s and revoked_at is null',
                 (delta, s['id']))
    conn.execute('update session_console_outages set ended_at=%s, credited_seconds=%s where ' +
                 ('id=%s' if outage_id is not None else 'session_id=%s and ended_at is null'),
                 (observed_at, credit, outage_id if outage_id is not None else s['id']))
    clear = '' if outage_id is not None else 'console_down_since=null, console_reconnect_deadline=null, console_agent_video_at=null,'
    # Falta de vídeo por lotação: a imagem volta na própria conexão, sem o navegador reconectar.
    generation = 0 if not bump_video or (s.get('console_agent_video_at') and outage_id is None) else 1
    s = conn.execute('update game_sessions set contract_ends_at=contract_ends_at+%s, ' + clear +
        'uncredited_seconds=uncredited_seconds+%s, console_video_generation=console_video_generation+%s '
        'where id=%s returning *', (delta, uncredited, generation, s['id'])).fetchone()
    sessions._event(conn, s['id'], 'console_reconnected', {'lost_seconds': duration, 'credited_seconds': credit,
        'uncredited_seconds': uncredited})
    if uncredited:
        incident(conn, s)
    if notify:
        notify_restored(conn, s, observed_at, credit, uncredited)
    return credit, uncredited


def notify_restored(conn, s, observed_at, credit, uncredited):
    notifications.notify(conn, str(s['user_id']), 'console_reconnected', {'segundos': credit, 'perdidos': uncredited},
        dedupe=f"console_back:{s['id']}:{observed_at.isoformat()}", link=f"/jogar/{s['id']}")


def screen_kwargs(data):
    screen = data.get('ps5_screen_recovery')
    return {'screen': screen} if screen else {}


def apply_guarded_history(conn, s, history, observed_at, *, screen=None):
    """Histórico do agente já reconfirmado: mesmo ledger e mesmas travas do caminho legado."""
    events = []
    for event in history:
        if not isinstance(event, dict):
            continue
        seq, start, end = event.get('sequence'), event.get('started_seconds_ago'), event.get('ended_seconds_ago')
        if (type(seq) is not int or not 0 < seq < 2**63
                or type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start <= 86400
                or type(end) not in (int, float) or not math.isfinite(end) or not 0 <= end <= start):
            continue
        events.append((observed_at-timedelta(seconds=start), observed_at-timedelta(seconds=end), seq))
    merged = []
    for start, end, seq in sorted(events):
        if merged and start <= merged[-1][1]:
            left, right, previous_seq = merged[-1]
            merged[-1] = (left, max(right, end), seq if end >= right else previous_seq)
        else:
            merged.append((start, end, seq))
    for start, end, seq in merged:
        current = conn.execute('select * from game_sessions where id=%s', (s['id'],)).fetchone()
        if current['status'] != 'active':
            return
        known = conn.execute('select ended_at from session_console_outages where session_id=%s and agent_sequence=%s',
                             (s['id'], seq)).fetchone()
        if known and known['ended_at'] is not None:
            continue
        covered = conn.execute('select max(ended_at) ended_at from session_console_outages where session_id=%s',
                               (s['id'],)).fetchone()['ended_at']
        if covered and end <= covered:
            continue
        player_wait = bool(current['console_down_since'] and end >= current['console_down_since'])
        if current['console_down_since']:
            if end < current['console_down_since']:
                # Histórico anterior e separado da espera atual. Credita seu próprio
                # intervalo, mantendo a queda de perfil e o prazo atual abertos.
                previous = conn.execute('select max(ended_at) ended_at from session_console_outages where session_id=%s',
                                        (s['id'],)).fetchone()['ended_at']
                start = max(start, previous or start, current['first_connected_at'], current['contract_starts_at'])
                if start >= end:
                    continue
                outage = conn.execute('''insert into session_console_outages(session_id,started_at,ended_at,agent_sequence)
                    values (%s,%s,%s,%s) returning id''', (s['id'], start, end, seq)).fetchone()
                if end > start + timedelta(seconds=int(get_settings(conn)['console_reconnect_timeout_seconds'])):
                    from . import sessions
                    lost = math.ceil(max(0, (min(end, current['contract_ends_at'])-start).total_seconds()))
                    conn.execute('update game_sessions set uncredited_seconds=uncredited_seconds+%s where id=%s', (lost, s['id']))
                    sessions.end_session(conn, current, 'failure')
                    return
                _credit_outage(conn, {**current, 'console_down_since': start}, end, outage_id=outage['id'])
                continue
            previous = conn.execute('select max(ended_at) ended_at from session_console_outages where session_id=%s',
                                    (s['id'],)).fetchone()['ended_at']
            start = max(start, previous or start, current['first_connected_at'], current['contract_starts_at'])
            if start < current['console_down_since']:
                deadline = start + timedelta(seconds=int(get_settings(conn)['console_reconnect_timeout_seconds']))
                conn.execute('update session_console_outages set started_at=%s where session_id=%s and ended_at is null',
                             (start, s['id']))
                conn.execute('update game_sessions set console_down_since=%s,console_reconnect_deadline=least(console_reconnect_deadline,%s) where id=%s',
                             (start, deadline, s['id']))
        closed = {'session_id': str(s['id']), 'session_active': True,
                  'streaming': False, 'seconds_without_video': (end-start).total_seconds()}
        if screen in SCREEN_CHECK_PENDING and seq == merged[-1][2]:
            player_wait = True
            closed['ps5_screen_recovery'] = screen
        if not current.get('console_agent_video_at') and not _apply_status(
                s['id'], closed, end, sequence=seq, historical=True, existing_conn=conn):
            return
        if not _apply_status(s['id'], {**closed, 'streaming': True}, end, sequence=seq,
                             historical=True, existing_conn=conn, player_wait=player_wait):
            return


def resolve_console_outages(n):
    from . import sessions
    with tx() as conn:
        rows = conn.execute("select id from game_sessions where status='active' and console_down_since is not null").fetchall()
    for row in rows:
        try:
            with tx() as conn:
                s = lock_session(conn, row['id'], skip_locked=True)
                if s and s['status'] == 'active' and s.get('console_agent_video_at'):
                    finish_player_recovery(conn, s, n)
                    continue
                if s and s['status'] == 'active' and s['console_down_since'] and (
                        n >= s['console_reconnect_deadline'] or must_release(conn, s, n)):
                    boundary = failure_boundary(conn, s)
                    failed = conn.execute('''select details from session_events where session_id=%s
                        and event_type='console_status_failed'
                        and (details->>'requested_at')::timestamptz >= %s
                        order by created_at desc limit 1''', (s['id'], boundary)).fetchone()
                    observed = s['console_observed_at'] and s['console_observed_at'] >= boundary
                    if not observed and not failed and n < boundary + timedelta(seconds=FINAL_OBSERVATION_GRACE):
                        continue
                    _log_end(s, 'agent_down' if observed else 'query_failed' if failed else 'wait_ceiling',
                             s['console_observed_at'])
                    sessions.end_session(conn, s, 'failure')
        except Exception as error:
            from .worker_isolation import error_location
            log.error('Falha ao resolver queda (%s em %s); demais sessões continuam.', type(error).__name__, error_location(error))
            try:
                from . import preparation
                with tx() as conn:
                    preparation.notify_staff(conn, 'staff_incident', {
                        'incidente': 'Falha na recuperação automática',
                        'detalhe': f"Verificar sessão {row['id']}; a recuperação será repetida."},
                        dedupe=f"outage-worker:{row['id']}", link='/admin/sessoes')
            except Exception as error:
                log.error('Não foi possível registrar alerta de recuperação (%s em %s).', type(error).__name__, error_location(error))
    return bool(rows)


def failure_boundary(conn, s):
    """Âncora persistente: reinícios e claims de consulta nunca renovam a espera."""
    _, nxt, tail = next_occupant(conn, s)
    return min(s['console_reconnect_deadline'], nxt - tail) if nxt else s['console_reconnect_deadline']


def _log_end(s, result, observed_at):
    log.info('console_end result=%s last_observed_at=%s query_observed_at=%s deadline=%s',
             result, s['console_observed_at'], observed_at, s['console_reconnect_deadline'])


def _record_failed_query(sid, requested_at):
    from . import sessions
    with tx() as conn:
        s = lock_session(conn, sid, skip_locked=True)
        if s and s['status'] == 'active' and s['console_down_since'] and requested_at >= failure_boundary(conn, s):
            sessions._event(conn, sid, 'console_status_failed', {'requested_at': requested_at.isoformat()})


def defer_time_up(s, now):
    """Exige uma observação no fim contratual; agente inacessível só ganha uma espera limitada."""
    if not s['first_connected_at'] or get_adapter(s['adapter_method']).simulated:
        return False
    if s['console_last_video_at'] and s['console_last_video_at'] >= s['contract_ends_at']:
        return False
    return now < s['contract_ends_at'] + timedelta(seconds=STATUS_QUERY_TIMEOUT + POLL_INTERVAL)


@observed('worker.console_fetch')
def _fetch(ref, session_id, method):
    from . import profile_guard
    try:
        adapter = get_adapter(method)
        res = adapter.get_stream_status(ref, str(session_id))
        observed_at = timeutil.now()
        data = res.data if not res.simulated else None
        if profile_guard.enabled(ref) and not res.ok and not (
                (ref.settings or {}).get('console_error_guard_enabled') is True
                and isinstance(data, dict) and data.get('session_id') == str(session_id)
                and data.get('session_active') is True and isinstance(data.get('console_error'), dict)):
            data = None
        if profile_guard.enabled(ref) and isinstance(data, dict):
            # Consulta dirigida à sessão: runtime vazio significa reinício, nunca autorização.
            if data.get('session_id') == '' and data.get('session_active') is False:
                data = {**data, 'session_id': str(session_id), 'screen_state': 'inconclusiva',
                        'profile_check': None, 'streaming': False}
            game = ref.settings.get('profile_recovery_game')
            if game and data.get('session_id') == str(session_id):
                check = data.get('profile_check')
                minimum = ref.settings.get('profile_recovery_min_generation', game['profile_generation_floor'])
                if (data.get('session_active') is True and data.get('streaming') is True
                        and data.get('screen_state') == 'confirmada'
                        and profile_guard.valid_proof(check, ref.settings.get('profile_version'),
                            data.get('video_generation'), observed_at, max_age=None)
                        and check['generation'] >= game['profile_generation_floor'] and check['generation'] > minimum):
                    return data, observed_at, _probe_clock()
                data = {**data, 'streaming': False}
                # Sem locks de banco durante OCR, conexão ou preparo. A máquina do agente
                # serializa tentativas, e só o status sob lock concede crédito/acesso na API.
                try:
                    prepared = adapter.prepare_console(ref, game)
                    profile_guard.require_prepared(adapter, ref, prepared)
                    proof = prepared.data.get('profile_check') if isinstance(prepared.data, dict) else None
                    if prepared.ok and profile_guard.valid_proof(proof, ref.settings.get('profile_version'),
                            proof.get('generation') if proof else None, timeutil.now()) and (
                            proof['generation'] >= game['profile_generation_floor'] and
                            proof['generation'] > ref.settings.get('profile_recovery_min_generation', game['profile_generation_floor'])):
                        ref.settings.update(profile_generation=proof['generation'], profile_proof_at=proof['at'])
                        adapter.start_stream(ref, str(session_id))
                        latest = adapter.get_stream_status(ref, str(session_id))
                        if latest.ok and not latest.simulated:
                            data = latest.data
                            observed_at = timeutil.now()
                except AdapterError:
                    pass  # A espera e seu prazo continuam persistidos; não renová-los.
        return data, observed_at if profile_guard.enabled(ref) else timeutil.now(), _probe_clock()
    except AdapterError:
        return None, timeutil.now(), _probe_clock()


def _apply_completed():
    # Mantém a observação publicada até concluir a transação de aplicação: outro
    # worker não pode declarar a falha entre retirar o future e registrar a volta.
    with _pending_lock:
        done = [(sid, future) for sid, future in _pending.items() if future.done() and sid not in _processing]
        _processing.update(sid for sid, _ in done)
    for sid, future in done:
        try:
            meta = _probe_meta.get(sid)
            if meta and meta['stop_event'] and meta['stop_event'].is_set():
                continue
            data, observed_at, completed_at = future.result()
            # Resposta lenta ainda contém o histórico autoritativo da volta. A espera
            # máxima é decidida no banco, nunca pelo timeout local deste processo.
            apply_console_status(sid, data, observed_at)
            if data is None and meta:
                _record_failed_query(sid, meta['requested_at'])
        except Exception:
            log.exception('Falha ao processar status do console')
        finally:
            with _pending_lock:
                if _pending.get(sid) is future:
                    del _pending[sid]
                    _probe_meta.pop(sid, None)
                _processing.discard(sid)


def has_active_session() -> bool:
    """Existe sessão ativa com mídia já conectada (vencida ou não)? Mantém o intervalo base do acompanhamento:
    `rows` só traz as vencidas pelo filtro de POLL_INTERVAL e ficaria vazio entre duas consultas."""
    with tx() as conn:
        return conn.execute("select 1 from game_sessions where status='active' and first_connected_at is not null limit 1").fetchone() is not None


@observed('worker.console_status')
def poll_console_sessions(n, stop_event=None):
    """Sem espera de rede. Um pedido por agente; resultados prontos são aplicados no mesmo ciclo."""
    _apply_completed()
    if stop_event and stop_event.is_set():
        return False
    with tx() as conn:
        rows = conn.execute("""select s.*, coalesce(cfg.agent_id,c.agent_id) agent_id
            from game_sessions s join consoles c on c.id=s.console_id
            left join console_connection_configs cfg on cfg.console_id=c.id
            where s.status='active' and s.first_connected_at is not null
            and """ + _status_due_clause('s.') + """
            order by s.console_status_checked_at nulls first, s.id""", _status_cutoffs(n)).fetchall()
        from . import profile_guard, launch_scripts
        candidates = []
        for s in rows:
            if get_adapter(s['adapter_method']).simulated:
                continue
            ref = profile_guard.bind_session(console_ref(conn, s['console_id']), s)
            ref.settings['control_epoch'] = control_epoch(conn, s['id'], server=True)
            ref.settings['video_60fps'] = get_settings(conn).get('player_video_60fps_enabled') is True
            if s['profile_guard_enabled'] and s['console_down_since'] and n < failure_boundary(conn, s):
                game = conn.execute('select g.* from games g join reservations r on r.game_id=g.id where r.id=%s',
                                    (s['reservation_id'],)).fetchone()
                if ref.settings.get('profile_version') == s['profile_version'] and ref.settings.get('profile_name_unique'):
                    try:
                        ref.settings['profile_recovery_min_generation'] = max(
                            s['profile_generation'], s['profile_interruption_generation'] or 0)
                        ref.settings['profile_recovery_game'] = {
                            **launch_scripts.game_payload(conn, s['console_id'], game),
                            'reservation_id': str(s['reservation_id']), 'recovery_session_id': str(s['id']),
                            'profile_generation_floor': max(s['profile_generation'], s['profile_generation_floor'])}
                    except Exception:
                        log.exception('Falha ao montar preparo seguro de recuperação')
            candidates.append((s, ref))
    with _pending_lock:
        for s, ref in candidates:
            if stop_event and stop_event.is_set():
                break
            if len(_pending) >= MAX_PENDING:
                break
            agent_key = str(s['agent_id'] or ref.agent_endpoint or s['console_id'])
            busy = {m['agent_key'] for sid, m in _probe_meta.items() if sid in _pending}
            if s['id'] in _pending or agent_key in busy:
                continue
            with tx() as conn:
                claimed = conn.execute('''select id from game_sessions where id=%s and status='active'
                    and ''' + _status_due_clause() + ' for update skip locked',
                    (s['id'], *_status_cutoffs(n))).fetchone()
                if not claimed:
                    continue
                conn.execute('update game_sessions set console_status_checked_at=%s where id=%s', (n, s['id']))
            # A rede só começa depois de soltar a transação que marcou a consulta.
            timeout = min(STATUS_QUERY_TIMEOUT, max(.1, float(getattr(get_adapter(s['adapter_method']), 'timeout', STATUS_QUERY_TIMEOUT))))
            _probe_meta[s['id']] = {'agent_key': agent_key, 'requested_at': n,
                                    'expires_at': _probe_clock() + timeout, 'stop_event': stop_event}
            future = _pool.submit(_fetch, ref, s['id'], s['adapter_method'])
            _pending[s['id']] = future
            future.add_done_callback(lambda _: _wake.set())
    _apply_completed()
    _worker_state.recovering = bool(resolve_console_outages(n))
    with _pending_lock:
        if rows or _pending:
            return True
    return has_active_session()


def wake_status_worker() -> None:
    """Acorda o acompanhamento de consoles (ex.: sessão que acabou de conectar) sem esperar o intervalo ocioso."""
    _wake.set()


class ConsoleStatusWorker(threading.Thread):
    """Laço de mídia independente do trabalho comercial de 15 s; conclusões acordam o laço imediatamente."""
    def __init__(self):
        super().__init__(daemon=True, name='locaplay-console-status')
        self._stopping = threading.Event()

    def run(self):
        use_worker_settings_cache()
        _backoff = IdleBackoff(POLL_INTERVAL, IDLE_MAX_INTERVAL)
        busy = True
        while not self._stopping.is_set():
            _wake.clear()  # antes de consultar: conclusão/wake durante o ciclo não se perde
            try:
                _worker_state.recovering = False
                busy = poll_console_sessions(timeutil.now(), self._stopping) is not False
                recovering = busy and _worker_state.recovering
            except Exception:
                busy = True
                recovering = False
                log.exception('Falha no acompanhamento da conexão do console')
            wait = _backoff.next_wait(busy)
            _wake.wait(min(wait, RECOVERY_POLL_INTERVAL) if recovering else wait)

    def request_stop(self):
        self._stopping.set()
        _wake.set()

    def stop(self):
        self.request_stop()
        if self.is_alive() and threading.current_thread() is not self:
            self.join()
