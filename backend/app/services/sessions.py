"""Sessões de jogo: alocação exclusiva, token efêmero de entrada, reconexão, encerramento automático.

- Token efêmero vinculado a user_id + reservation_id + console_id, armazenado como hash, expira no fim contratual.
- Um único controlador por console (índice único parcial em game_sessions).
- O fim do tempo é aplicado pelo SERVIDOR (worker) mesmo sem navegador aberto; comandos após o fim são recusados.
"""
import logging
import time
from datetime import timedelta

from psycopg.types.json import Jsonb
from psycopg.errors import ExclusionViolation

from ..core import security, timeutil
from ..core.db import audit_event, insert, tx
from ..core.errors import AppError, conflict, forbidden, not_found
from ..gamebridge import AdapterError, get_adapter
from ..gamebridge.contract import validate_command
from .. import turn
from . import agent_audit, agent_capacity, capacity_compensation, console_power, direct_test, forced_end, legal, notifications, owner_settlements, preparation, scheduling, profile_guard
from .consoles import console_ref
from .settings_store import get_settings, require_enabled
from .console_reconnect import (player_video_deadline, apply_console_status, resolve_console_outages, lock_session,
                                close_on_end, used_seconds, incident, control_epoch)

log = logging.getLogger('locaplay.sessions')


def _no_connection() -> AppError:
    """Card 593: console que perdeu o método de conexão vira erro tratado nas ações do jogador, nunca 500."""
    log.warning('event=session.console_unconfigured')
    return AppError(503, 'console_unconfigured',
                    'O console desta sessão está sem conexão configurada. Fale com o suporte pelo site.')


def _event(conn, session_id, kind: str, details: dict | None = None) -> None:
    conn.execute('insert into session_events(session_id, event_type, details) values (%s,%s,%s)',
                 (session_id, kind, Jsonb(details or {})))


def prepare_session(conn, r: dict) -> dict:
    """Libera o console para a reserva (chamado pelo worker no início ou no primeiro acesso)."""
    from .spectators import registry as spectator_registry
    spectator_registry.revoke_console(str(r['console_id']))
    from .spectator_authority import before_prepare
    before_prepare(conn, r['console_id'])
    # Serializa a liberação do console com a troca da configuração de conexão.
    conn.execute('select id from consoles where id=%s for update', (r['console_id'],))
    s = conn.execute('select * from game_sessions where reservation_id=%s', (r['id'],)).fetchone()
    from .psapp_flow import require_console_link
    require_console_link(conn, r['console_id'], existing_session=s is not None)
    if s is None:
        from .psapp_inventory import require_game
        # Reserva já paga: sem lista recente, vale o último inventário com sucesso deste PS5/conta/vínculo.
        require_game(conn, r['console_id'], r['game_id'], for_play=True, allow_stale=True)
    from .ps5_psn import require_room_admission
    ref = console_ref(conn, r['console_id'])
    require_room_admission(conn, ref, s['id'] if s else None)
    if r.get('player_count', 1) == 2 and (s is None or s['status'] == 'ready'):
        from . import multiplayer
        multiplayer.prepare_guest_context(conn, r, ref)
    if s:
        if s.get('profile_guard_enabled'):
            if s.get('profile_interrupted_at') or (s.get('console_down_since') and not s.get('console_agent_video_at')):
                raise conflict('profile_interrupted', 'Sessão interrompida pela proteção de perfil. Aguarde a equipe.')
            check = profile_guard.preparation_proof(conn, r['id'], ref, active=s['status'] == 'active')
            if check['generation'] != s['profile_generation'] or check['profile_version'] != s['profile_version']:
                raise conflict('profile_unconfirmed', 'O preparo pertence a outra geração da sessão.')
        return s
    proof = profile_guard.preparation_proof(conn, r['id'], ref) if profile_guard.enabled(ref) else None
    # Same row lock as set_preference: either copy the committed opt-out, or let
    # the preference update wait until the inserted session is visible to it.
    # Also reread the end shifted by preparation before computing contracted time.
    r = conn.execute('select * from reservations where id=%s for update', (r['id'],)).fetchone()
    # Fim empurrado = contrato começa quando o console ficou pronto (sem empurrão: o próprio início da reserva).
    starts = max(r['starts_at'], r['ends_at'] - timedelta(minutes=r['minutes']))
    # Tempo extra do jogador (clique → imagem na tela): já reservado no intervalo bloqueado, entra no fim do contrato.
    bonus = scheduling.join_bonus(get_settings(conn))
    ends = min(r['ends_at'] + bonus, r['blocked_until'])
    if ends > r['ends_at']:
        conn.execute('update reservations set ends_at=%s where id=%s', (ends, r['id']))
        r = {**r, 'ends_at': ends}
    method = conn.execute('select method from console_connection_configs where console_id=%s', (r['console_id'],)).fetchone()
    s = insert(conn, 'game_sessions', {
        'reservation_id': r['id'], 'user_id': r['user_id'], 'console_id': r['console_id'], 'status': 'ready',
        'adapter_method': method['method'] if method else 'unconfigured', 'released_at': timeutil.now(),
        'contract_starts_at': starts, 'contract_ends_at': r['ends_at'],
        'spectator_broadcast_allowed': r['spectator_broadcast_allowed'],
        'profile_guard_enabled': proof is not None, 'profile_version': proof['profile_version'] if proof else None,
        'profile_generation': proof['generation'] if proof else None,
        'profile_proof_at': proof['at'] if proof else None})
    if r.get('player_count', 1) == 2:
        ready = conn.execute("select ready_at from console_preparations where reservation_id=%s and status='ready'", (r['id'],)).fetchone()
        if not ready or not ready['ready_at']:
            raise conflict('multiplayer_unavailable', 'Segundo assento indisponível para esta reserva.')
        conn.execute('update game_sessions set guest_joined_at=%s where id=%s', (ready['ready_at'], s['id']))
    if r.get('direct_only_sale'):
        conn.execute('update game_sessions set direct_only_sale=true where id=%s', (s['id'],))
        s = {**s, 'direct_only_sale': True}
    conn.execute("update reservations set status='active' where id=%s", (r['id'],))
    _event(conn, s['id'], 'console_released')
    return s


def _cancel_join_attempt(conn, session, connection_id, token, now):
    """Reverte apenas a primeira ativação desta tentativa, sem desfazer outra aba."""
    current = lock_session(conn, session['id'])
    connection = conn.execute('select * from session_connections where id=%s',
                              (connection_id,)).fetchone()
    conn.execute("""update session_input_tokens set revoked_at=%s,revoke_reason='stream_unconfirmed'
                    where session_id=%s and token_hash=%s and revoked_at is null""",
                 (now, session['id'], security.sha256(token)))
    conn.execute("""update session_connections set disconnected_at=%s,disconnect_reason='stream_unconfirmed'
                    where id=%s and disconnected_at is null""", (now, connection_id))
    # O próximo join grava 'replaced' sob o mesmo lock. A limpeza preserva esse
    # motivo para impedir que uma resposta atrasada reverta a entrada da nova aba.
    initial = conn.execute("""select event_type from session_events where session_id=%s
        and event_type in ('initial_stream_pending','initial_stream_confirmed','initial_stream_cancelled')
        order by id desc limit 1""", (session['id'],)).fetchone()
    if (((initial and initial['event_type'] == 'initial_stream_pending')
         or (not initial and session['first_connected_at'] is None))
            and current and current['status'] == 'active'
            and not current.get('profile_interrupted_at') and connection
            and not conn.execute('''select 1 from session_connections where session_id=%s
                                    and id<>%s and disconnected_at is null''',
                                 (session['id'], connection_id)).fetchone()):
        conn.execute("""update game_sessions set status='ready',first_connected_at=null,last_connected_at=null,
                        console_down_since=null,console_reconnect_deadline=null,console_agent_video_at=null,forced_end_at=null
                        where id=%s""", (session['id'],))
        conn.execute('delete from session_console_outages where session_id=%s and ended_at is null',
                     (session['id'],))
        conn.execute('delete from session_capacity_video_outages where session_id=%s', (session['id'],))
        _event(conn, session['id'], 'initial_stream_cancelled')
        reversed_payment = conn.execute("""select status from payments where reservation_id=%s
            and not is_duplicate and status in ('refunded','charged_back') limit 1""",
            (session['reservation_id'],)).fetchone()
        if reversed_payment:
            from .payments import _close_reversed_reservation
            reservation = conn.execute('select * from reservations where id=%s',
                                       (session['reservation_id'],)).fetchone()
            _close_reversed_reservation(conn, reservation,
                'refunded' if reversed_payment['status'] == 'refunded' else 'cancelled',
                'Pagamento revertido durante tentativa de entrada')


def in_progress(conn, user_id, reservation_id=None) -> bool:
    """Há sessão já iniciada (o jogador chegou a entrar) e ainda não encerrada."""
    return conn.execute("""select 1 from game_sessions where user_id=%s and status in ('ready','active')
                           and first_connected_at is not null and (%s::uuid is null or reservation_id=%s::uuid)
                           limit 1""", (user_id, reservation_id, reservation_id)).fetchone() is not None


def join(user, reservation_id, input_device: str, ip: str, ua: str) -> dict:
    from .spectators import registry as spectator_registry
    spectator_registry.revoke_user(str(user.user_id))  # before ensure_now/preparation
    if input_device not in ('keyboard_mouse', 'gamepad'):
        raise AppError(422, 'validation_error', 'Escolha teclado e mouse ou controle.')
    n = timeutil.now()
    with tx() as conn:
        r0 = conn.execute('''select r.user_id, r.console_id, r.starts_at, r.ends_at, r.status, p.status p_status,
                             (to_jsonb(r)->>'direct_only_sale')::boolean direct, r.rescheduled_from from reservations r
                             left join console_preparations p on p.reservation_id=r.id where r.id=%s''', (reservation_id,)).fetchone()
        if r0 and str(r0['user_id']) == user.user_id:
            from .spectator_authority import revoke
            revoke(conn, user.user_id, reservation_id)
    from .spectator_transport import wake_revocations
    wake_revocations()  # Never wait for agent I/O on the player's join path.
    # Card 655: sem o aceite não se começa a jogar; sessão que já começou segue (reconexão). Vem antes da marca
    # abaixo: esta recusa não é uma tentativa que nós deixamos de atender.
    if r0 and str(r0['user_id']) == user.user_id and r0['status'] in ('confirmed', 'active'):
        with tx() as conn:
            if not in_progress(conn, user.user_id, reservation_id):
                legal.require_accepted(conn, user.user_id)
    if r0 and str(r0['user_id']) == user.user_id and r0['rescheduled_from']:
        from . import refund_obligations
        with tx(user.user_id) as conn:
            blocked = refund_obligations.chain_blocked(conn, reservation_id)
            if blocked:
                audit_event(conn, 'reservation.replacement_entry_blocked', 'reservations', reservation_id)
        if blocked:
            raise conflict('replacement_under_review', 'Sua reserva está em análise. Fale com o suporte.')
    # Card 422: em venda direta, guarda que o dono tentou entrar no horário pago, mesmo que a entrada falhe
    # adiante. Transação própria para a recusa não desfazer o registro.
    if (r0 and r0.get('direct') is True and str(r0['user_id']) == user.user_id
            and r0['status'] in ('confirmed', 'active') and r0['starts_at'] <= n
            and (n < r0['ends_at'] or r0['p_status'] == 'pending')):
        with tx() as conn:
            conn.execute('update reservations set direct_join_attempt_at=coalesce(direct_join_attempt_at,%s) where id=%s',
                         (n, reservation_id))
    # Preparação em andamento vale mesmo após o fim original: o tempo do cliente só começa com o console pronto.
    if (r0 and str(r0['user_id']) == user.user_id and r0['status'] == 'confirmed' and r0['starts_at'] <= n
            and (n < r0['ends_at'] or r0['p_status'] == 'pending')):
        # Console precisa estar pronto (acordado, jogo aberto). Transação própria: a falha fica registrada.
        state = preparation.ensure_now(reservation_id)
        if state == 'pending':
            raise AppError(409, 'console_preparing', 'Estamos ligando o console e abrindo o jogo. Seu tempo só começa a contar '
                           'quando ele estiver pronto; você entra automaticamente.')
        if state == 'failed':
            raise AppError(409, 'console_unavailable', 'O console não ficou pronto por um problema técnico. Seu tempo não foi '
                           'consumido: a equipe foi avisada e vai remarcar ou reembolsar sua reserva.')
        from .psapp_inventory import ensure_fresh_background
        ensure_fresh_background(r0['console_id'])   # sem esperar I/O no join; o preparo usa o último sucesso
    with tx() as conn:
        if input_device == 'keyboard_mouse':
            require_enabled(conn, 'keyboard_mouse_enabled', 'Jogar com teclado e mouse está desativado no momento. Use um controle.')
        if r0 and str(r0['user_id']) == user.user_id and r0['rescheduled_from']:
            from . import refund_obligations
            if refund_obligations.chain_blocked(conn, reservation_id):
                # Auditoria em transação própria para sobreviver ao rollback da recusa.
                with tx(user.user_id) as audit_conn:
                    audit_event(audit_conn, 'reservation.replacement_entry_blocked', 'reservations', reservation_id)
                raise conflict('replacement_under_review', 'Sua reserva está em análise. Fale com o suporte.')
        r = conn.execute('select * from reservations where id=%s for update', (reservation_id,)).fetchone()
        if not r or str(r['user_id']) != user.user_id:
            raise not_found('Reserva não encontrada.')
        if r['status'] == 'needs_resolution':
            raise AppError(409, 'console_unavailable', r['resolution_notes'] or 'Reserva em resolução pela equipe.')
        if r['status'] not in ('confirmed', 'active'):
            raise forbidden('Reserva sem pagamento confirmado ou já encerrada.', code='reservation_not_active')
        # Card 655: de novo sob a trava, para a reserva que acabou de ser confirmada.
        if not in_progress(conn, user.user_id, reservation_id):
            legal.require_accepted(conn, user.user_id)
        from .payments import full_refund_pending
        already_connected = conn.execute("""select 1 from game_sessions where reservation_id=%s
            and status='active' and first_connected_at is not null""", (r['id'],)).fetchone()
        if not already_connected and full_refund_pending(conn, r['id']):
            raise conflict('refund_in_progress', 'O reembolso integral está em processamento. Aguarde a confirmação.')
        if n < r['starts_at']:
            raise AppError(409, 'too_early', 'Sua sessão ainda não começou.', {'starts_at': r['starts_at'].isoformat()})
        if n >= r['ends_at']:
            raise AppError(409, 'session_over', 'O período contratado já terminou.')
        other = conn.execute("""select id from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')
                                and reservation_id<>%s""", (r['console_id'], r['id'])).fetchone()
        if other:
            raise conflict('console_busy', 'O console ainda está em uso pela sessão anterior. Aguarde alguns instantes.')
        try:
            with conn.transaction():
                s = prepare_session(conn, r)
        except ExclusionViolation:
            raise conflict('console_busy', 'O aparelho físico está em uso por outra reserva.')
        r = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()   # fim pode ter ganho o tempo extra
        s = conn.execute('select * from game_sessions where id=%s for update', (s['id'],)).fetchone()
        if s['status'] not in ('ready', 'active') or (s['forced_end_at'] and s['forced_end_at'] <= n):
            raise forbidden('Sessão encerrada.', code='session_over')
        # Em reposição, preservar o controle anterior até confirmar a nova entrada.
        if not r.get('rescheduled_from'):
            conn.execute("""update session_input_tokens set revoked_at=%s, revoke_reason='reconnected'
                            where session_id=%s and revoked_at is null""", (n, s['id']))
            conn.execute("update session_connections set disconnected_at=%s, disconnect_reason='replaced' where session_id=%s and disconnected_at is null",
                         (n, s['id']))
        token = security.new_token()
        insert(conn, 'session_input_tokens', {'session_id': s['id'], 'user_id': user.user_id, 'reservation_id': r['id'],
                                              'console_id': r['console_id'], 'token_hash': security.sha256(token),
                                              'expires_at': r['ends_at']})
        connection = insert(conn, 'session_connections', {'session_id': s['id'], 'ip': ip, 'user_agent': (ua or '')[:300]})
        if s['first_connected_at'] is None:
            _event(conn, s['id'], 'initial_stream_pending')
        first_video_wait = s['first_connected_at'] is None and s['adapter_method'] != 'unconfigured' and not get_adapter(s['adapter_method']).simulated
        if first_video_wait:
            deadline = n + timedelta(seconds=int(get_settings(conn)['console_reconnect_timeout_seconds']))
            conn.execute('insert into session_console_outages(session_id, started_at) values (%s,%s)', (s['id'], n))
            conn.execute("""update game_sessions set status='active', input_device=%s, first_connected_at=coalesce(first_connected_at,%s),
                            last_connected_at=%s, console_down_since=%s, console_reconnect_deadline=%s,
                            console_agent_video_at=%s, console_video_generation=console_video_generation+1
                            where id=%s""", (input_device, n, n, n, deadline, n, s['id']))
        else:
            conn.execute("""update game_sessions set status='active', input_device=%s, first_connected_at=coalesce(first_connected_at,%s),
                            last_connected_at=%s where id=%s""", (input_device, n, n, s['id']))
        _event(conn, s['id'], 'joined', {'input_device': input_device})
        ref = profile_guard.bind_session(console_ref(conn, r['console_id']), s)
        ref.settings['require_media'] = s['first_connected_at'] is None
        ref.settings['control_epoch'] = control_epoch(conn, s['id'])
        if 'unconfigured' in (s['adapter_method'], ref.method):
            raise _no_connection()   # dentro da transação: nada muda (tempo, controle, conexão)
    from .console_reconnect import wake_status_worker
    wake_status_worker()  # acompanhamento de consoles em intervalo ocioso volta ao ritmo normal
    adapter = get_adapter(ref.method)
    try:
        stream = adapter.start_stream(ref, str(s['id']))
        if not stream.ok or (not adapter.simulated and stream.simulated):
            raise AdapterError('media_unconfirmed', 'O agente ainda não confirmou a transmissão do console.')
    except AdapterError as e:
        with tx() as conn:
            _cancel_join_attempt(conn, s, connection['id'], token, timeutil.now())
            if s.get('profile_guard_enabled'):
                conn.execute("""update session_input_tokens set revoked_at=%s,revoke_reason='profile_unconfirmed'
                                where session_id=%s and revoked_at is null""", (timeutil.now(), s['id']))
                conn.execute('''update console_preparations set profile_check=null,
                                last_message='Entrada bloqueada: refaça o preparo seguro do perfil.'
                                where reservation_id=%s''', (s['reservation_id'],))
            _event(conn, s['id'], 'stream_error', {'code': e.code})
            insert(conn, 'service_incidents', {'console_id': r['console_id'], 'reservation_id': r['id'], 'kind': 'stream_failure',
                                               'description': f'Falha ao iniciar stream: {e.code}'})
        message = ('Inconclusivo: não foi possível confirmar a imagem do console no agente. '
                   'Peça ao dono para conferir a rede/IP e o registro do console e refazer o preparo. '
                   'O suporte foi notificado; esta tentativa não iniciou a contagem de tempo.'
                   if s['first_connected_at'] is None else
                   'Não foi possível iniciar a transmissão. O suporte foi notificado; '
                   'o tempo perdido por falha da plataforma será compensado conforme a política.')
        raise AppError(503, 'stream_unavailable', message)
    with tx(user.user_id) as conn:
        # A chamada ao adaptador ocorreu fora da transação; revalidar antes de entregar o token.
        finance_blocked = False
        if r.get('rescheduled_from'):
            from . import refund_obligations
            finance_blocked = refund_obligations.chain_blocked(conn, reservation_id)
        # Serializa com encerramento e substituição de aba durante a chamada ao agente.
        current = lock_session(conn, s['id'])
        n = timeutil.now()
        authorized = conn.execute('''select 1 from session_input_tokens where session_id=%s and token_hash=%s
                                     and revoked_at is null and expires_at>%s''',
                                  (s['id'], security.sha256(token), n)).fetchone()
        rejected = (finance_blocked or not current or current['status'] not in ('ready', 'active') or not authorized
                    or current['contract_ends_at'] <= n or current.get('profile_interrupted_at')
                    or (current['forced_end_at'] and current['forced_end_at'] <= n))
        if rejected:
            _cancel_join_attempt(conn, s, connection['id'], token, n)
            if finance_blocked:
                audit_event(conn, 'reservation.replacement_entry_blocked', 'reservations', reservation_id)
        else:
            if r.get('rescheduled_from'):
                conn.execute("""update session_input_tokens set revoked_at=%s, revoke_reason='reconnected'
                    where session_id=%s and token_hash<>%s and revoked_at is null""",
                    (n, s['id'], security.sha256(token)))
                conn.execute("""update session_connections set disconnected_at=%s, disconnect_reason='replaced'
                    where session_id=%s and id<>%s and disconnected_at is null""", (n, s['id'], connection['id']))
            _event(conn, s['id'], 'initial_stream_confirmed')
    # Confirma a limpeza antes de propagar o erro ao cliente.
    if rejected:
        if finance_blocked:
            raise conflict('replacement_under_review', 'Sua reserva está em análise. Fale com o suporte.')
        raise conflict('input_revoked', 'Entrada substituída ou sessão encerrada durante a conexão.')
    return {'session_id': str(s['id']), 'input_token': token, 'connection_id': str(connection['id']), 'contract_ends_at': r['ends_at'].isoformat(),
            'server_time': n.isoformat(), 'simulated': adapter.simulated, 'stream': stream.to_dict()}


def _token_session(conn, session_id, token: str, *, recovery=False) -> dict:
    n = timeutil.now()
    t = conn.execute("""select t.*, s.status s_status, s.contract_ends_at from session_input_tokens t
                        join game_sessions s on s.id=t.session_id
                        join users u on u.id=t.user_id where t.token_hash=%s
                        and u.deleted_at is null and u.status not in ('deleted','suspended')""", (security.sha256(token or ''),)).fetchone()
    if not t or str(t['session_id']) != str(session_id):
        raise forbidden('Token de controle inválido.', code='invalid_input_token')
    s = conn.execute('select * from game_sessions where id=%s', (session_id,)).fetchone()
    media_recovery = (recovery and s.get('console_down_since') and s.get('console_agent_video_at')
                      and n <= player_video_deadline(s))
    if t['revoked_at'] or t['s_status'] != 'active' or (s.get('forced_end_at') and s['forced_end_at'] <= n) or (
            not media_recovery and (t['expires_at'] <= n or t['contract_ends_at'] <= n)):
        raise forbidden('Controle revogado: sessão encerrada ou token expirado.', code='input_revoked')
    if s.get('profile_interrupted_at') or (s.get('profile_guard_enabled') and s.get('console_down_since') and not media_recovery):
        raise forbidden('Controle bloqueado pela proteção de perfil.', code='input_revoked')
    if s.get('profile_guard_enabled'):
        ref = console_ref(conn, t['console_id'])
        if (not ref.settings.get('profile_name_unique') or ref.settings.get('profile_version') != s['profile_version']):
            raise forbidden('Perfil aprovado alterado. Acesso bloqueado.', code='input_revoked')
    return t


def _reactivate_agent(session_id, token: str, adapter, ref, *, recovery=False) -> None:
    """Reativa no agente somente se o token ainda vale, sob o lock que toda revogação disputa (card 428).

    Quem não obtém o lock falha na hora (409 transitório), sem enfileirar conexões do pool atrás da chamada.

    A chamada ao agente fica dentro do lock de propósito: a revogação só confirma depois dela e, por isso, o
    corte no agente chega por último. `no key update` não bloqueia as chaves estrangeiras da sessão. O tempo
    da chamada é limitado pelo timeout do adaptador; resposta atrasada é recusada pela geração de controle.
    """
    with tx() as conn:
        if not conn.execute('select id from game_sessions where id=%s for no key update skip locked',
                            (session_id,)).fetchone():
            raise conflict('console_reconnecting', 'Controle pausado durante a reconexão.')
        _token_session(conn, session_id, token, recovery=recovery)
        ref.settings['control_epoch'] = control_epoch(conn, session_id)
        adapter.start_stream(ref, str(session_id))


def video_ready(session_id, token: str, generation: int) -> dict:
    from . import console_reconnect
    security.rate_limit(f'video-ready:{session_id}', 20, 60)
    with tx() as conn:
        s = console_reconnect.lock_session(conn, session_id)
        _token_session(conn, session_id, token, recovery=True)
        n = timeutil.now()
        credited = False
        if s and s['status'] == 'active' and s['console_video_generation'] == generation:
            # Pode encerrar a sessão por prazo vencido; a prova abaixo só entra depois dessa decisão.
            credited = console_reconnect.finish_player_recovery(conn, s, n, confirmed=True)
            # Prova durável de que o vídeo desta geração chegou ao navegador (venda em modo direto).
            conn.execute("""insert into session_events(session_id, event_type, details)
                            select %s, 'player_video', '{}'::jsonb where not exists
                            (select 1 from session_events where session_id=%s and event_type='player_video')""",
                         (session_id, session_id))
    return {'credited': credited, 'server_time': n.isoformat()}


def webrtc_offer(session_id, token: str, offer: dict) -> dict:
    """Vídeo do console no navegador: só quem tem o token de controle válido da sessão recebe a transmissão."""
    if not isinstance(offer, dict) or offer.get('type') != 'offer' or not isinstance(offer.get('sdp'), str) or len(offer['sdp']) > 20000:
        raise AppError(400, 'invalid_offer', 'Oferta de vídeo inválida.')
    security.rate_limit(f'webrtc:{session_id}', 20, 60)
    with tx() as conn:
        t = _token_session(conn, session_id, token, recovery=True)
        s = conn.execute('select * from game_sessions where id=%s', (session_id,)).fetchone()
        ref = profile_guard.bind_session(console_ref(conn, t['console_id']), s)
        policy = get_settings(conn)
        ref.settings['input_policy'] = {'share_button_enabled': policy.get('share_button_enabled') is True}
        max_kbps = int(policy.get('player_video_max_kbps') or 4000)   # Parâmetros do painel
        ref.settings['video_60fps'] = policy.get('player_video_60fps_enabled') is True
    if ref.method == 'unconfigured':
        raise _no_connection()
    adapter = get_adapter(ref.method)
    agent_offer = {'type': 'offer', 'sdp': offer['sdp']}
    ice_servers = turn.offer_servers(session_id, offer.get('turn_ticket'))
    if ice_servers:
        agent_offer['ice_servers'] = ice_servers
    if offer.get('device_family') in ('ios', 'android', 'desktop'):
        agent_offer['device_family'] = offer['device_family']
    def attempt(number):
        started = time.monotonic()
        outcome = 'exception'
        try:
            result = adapter.webrtc_offer(ref, str(session_id), agent_offer, max_kbps)
            answer = (result.data or {}).get('answer') or {}
            outcome = 'ok' if result.ok and answer.get('type') == 'answer' and answer.get('sdp') else 'agent_rejected'
            if outcome == 'agent_rejected' and result.state in ('connecting', 'degraded', 'error'):
                outcome = 'agent_' + result.state
            return result
        except AdapterError as exc:
            outcome = exc.code if exc.code in ('input_revoked', 'not_implemented', 'agent_unreachable',
                                                'agent_unavailable', 'agent_error') else 'adapter_error'
            raise
        finally:
            log.info('event=webrtc.offer_attempt session=%s attempt=%s result=%s duration_ms=%d',
                     str(session_id)[:8], number, outcome, int((time.monotonic() - started) * 1000))
    try:
        try:
            res = attempt(1)
        except AdapterError as e:
            if e.code != 'input_revoked' or profile_guard.enabled(ref):
                raise
            # O agente perdeu a associação com a sessão (reinício, queda da conexão com o console…). O token acabou
            # de ser validado — a API é a autoridade —, então revalida, reativa no agente e tenta uma vez mais.
            _reactivate_agent(session_id, token, adapter, ref, recovery=True)
            res = attempt(2)
    except AdapterError as e:
        status = 501 if e.code == 'not_implemented' else 503
        raise AppError(status, 'video_unavailable', e.message)
    answer = (res.data or {}).get('answer') or {}
    if not res.ok or answer.get('type') != 'answer' or not answer.get('sdp'):
        code = (res.data or {}).get('code')
        if code == 'n12_capacidade_host':
            raise AppError(503, code, 'O vídeo está ocupado no momento. Tente novamente em instantes.')
        restarting = code == 'agent_restart_pending'
        raise AppError(503, 'agent_restart_pending' if restarting else 'video_unavailable',
                       res.message or 'O agente do console não conseguiu iniciar o vídeo.')
    return {'answer': {'type': 'answer', 'sdp': answer['sdp']}, 'message': res.message}


def send_input(session_id, token: str, command: dict) -> dict:
    security.rate_limit(f'input:{session_id}', 3600, 60)  # ~60 comandos/s (botões + analógicos)
    with tx() as conn:
        t = _token_session(conn, session_id, token)
        if conn.execute('select console_down_since from game_sessions where id=%s', (session_id,)).fetchone()['console_down_since']:
            raise forbidden('Controle pausado durante a reconexão.', code='console_reconnecting')
        try:
            command = validate_command(command)
        except AdapterError as e:
            raise AppError(400, e.code, e.message)
        uses_share = command.get('name') == 'share' or 'share' in command.get('buttons', ())
        share_enabled = uses_share and get_settings(conn).get('share_button_enabled') is True
        if uses_share and not share_enabled:
            raise AppError(400, 'blocked_command', 'O botão Share está bloqueado nesta plataforma.')
        s = conn.execute('select * from game_sessions where id=%s', (session_id,)).fetchone()
        ref = profile_guard.bind_session(console_ref(conn, t['console_id']), s)
        ref.settings['input_policy'] = {'share_button_enabled': share_enabled}
    if ref.method == 'unconfigured':
        raise _no_connection()
    adapter = get_adapter(ref.method)
    try:
        try:
            res = adapter.send_input(ref, str(session_id), command)
        except AdapterError as e:
            if e.code != 'input_revoked' or profile_guard.enabled(ref):
                raise
            # O agente só perdeu a associação: revalida o token (autoridade é a API), reativa e reenvia uma vez.
            _reactivate_agent(session_id, token, adapter, ref)
            res = adapter.send_input(ref, str(session_id), command)
    except AdapterError as e:
        status = 400 if e.code in ('invalid_command', 'blocked_command') else 403
        raise AppError(status, e.code, e.message)
    return res.to_dict()


def should_standby(conn, ref, s: dict) -> bool:
    """Hibernar ao fim da sessão: parâmetros globais + cadastro do console, sem reserva começando em breve."""
    if s.get('profile_interrupted_at'):
        return False  # D1: apenas soltar a conexão; não interferir no console de outro perfil
    return console_power.should_standby(conn, ref, s['console_id'], exclude_session=s['id'],
                                        exclude_reservation=s['reservation_id'])


def _continue_with_next(conn, s: dict, n):
    """Sessão contínua: o mesmo jogador tem a próxima reserva do MESMO jogo no MESMO console logo em seguida.

    A próxima reserva é antecipada para começar agora (com os minutos dela), marcada como pronta sem nova
    preparação (o console já está com o jogo aberto) e a sessão é liberada. A tela do jogador entra sozinha nela.
    """
    if s.get('profile_guard_enabled'):
        return None  # outra reserva exige preparo próprio; prova não é transferível entre sessões
    if s.get('adapter_method') == 'remote_play_native':
        ref = console_ref(conn, s['console_id'])
        if (ref.platform_code == 'PS5' and ref.settings.get('network_route') == 'internet_psn'
                and get_settings(conn).get('ps5_psn_enabled') is not True):
            return None  # reversão drena a reserva atual sem admitir a sucessora
    r1 = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
    r2 = conn.execute('''select * from reservations where user_id=%s and console_id=%s and game_id=%s and id<>%s
                         and status='confirmed' and starts_at >= %s and starts_at <= %s
                         and not exists (select 1 from game_sessions x where x.reservation_id=reservations.id)
                         order by starts_at limit 1''',
                      (s['user_id'], s['console_id'], r1['game_id'], r1['id'], r1['starts_at'],
                       r1['blocked_until'] + timedelta(minutes=1))).fetchone()
    if not r2:
        return None
    if r1.get('player_count', 1) == 2 or r2.get('player_count', 1) == 2:
        return None  # Cada reserva multiplayer exige preparo e limpeza próprios.
    if r2['starts_at'] > n:                              # antecipa para agora (o intervalo do anterior já foi liberado)
        # O worker encerra várias sessões por transação e pode manter agentes de itens
        # anteriores. Não esperar outra trava aqui evita inversão com uma reserva.
        # Se houver disputa, a próxima reserva segue no fluxo normal, sem antecipação.
        locked_console = conn.execute('select id from consoles where id=%s for update skip locked', (s['console_id'],)).fetchone()
        if not locked_console:
            return None
        agent_id = agent_capacity.for_console(conn, s['console_id'])
        if agent_id is not None:
            locked = conn.execute('select pg_try_advisory_xact_lock(8152026, hashtext(%s::uuid::text)) as acquired', (agent_id,)).fetchone()
            if not locked['acquired']:
                return None
        r2 = conn.execute("""select * from reservations where id=%s and status='confirmed'
            and user_id=%s and console_id=%s and game_id=%s
            and not exists (select 1 from game_sessions x where x.reservation_id=reservations.id)
            for update skip locked""", (r2['id'], s['user_id'], s['console_id'], r1['game_id'])).fetchone()
        if not r2 or r2.get('player_count', 1) == 2 or r2['starts_at'] <= n:
            return None
        if not scheduling.runtime_slot_available(conn, r2['console_id'], n,
                                                 n + (r2['blocked_until'] - r2['starts_at']), exclude=r2['id']):
            return None
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (n, n + (r2['ends_at'] - r2['starts_at']), n + (r2['blocked_until'] - r2['starts_at']), r2['id']))
    else:
        r2 = conn.execute("""select * from reservations where id=%s and status='confirmed'
            and user_id=%s and console_id=%s and game_id=%s and starts_at<=%s
            and not exists (select 1 from game_sessions x where x.reservation_id=reservations.id)
            for update skip locked""", (r2['id'], s['user_id'], s['console_id'], r1['game_id'], n)).fetchone()
        if not r2 or r2.get('player_count', 1) == 2:
            return None
    conn.execute('''insert into console_preparations(reservation_id, console_id, status, attempts, last_message, ready_at, created_at)
                    values (%s,%s,'ready',0,'Continuação da sessão anterior: console já com o jogo aberto.',%s,%s)
                    on conflict (reservation_id) do update set status='ready', ready_at=excluded.ready_at,
                      last_message=excluded.last_message''', (r2['id'], r2['console_id'], n, n))
    s2 = prepare_session(conn, r2)
    _event(conn, s2['id'], 'continuation_of', {'session_id': str(s['id'])})
    scheduling.recompute_queue(conn, s['console_id'])
    return s2


def _pre_entry_console_incident(conn, s: dict) -> None:
    """Ocorrência vinculada à venda, sem afirmar que houve vídeo ou jogo."""
    if not conn.execute("select 1 from service_incidents where reservation_id=%s and kind='console_failure' and resolved_at is null",
                        (s['reservation_id'],)).fetchone():
        insert(conn, 'service_incidents', {'console_id': s['console_id'], 'reservation_id': s['reservation_id'],
            'kind': 'console_failure', 'description': 'Indisponibilidade do console antes da entrada; verificar a reserva.'})


def end_session(conn, s: dict, reason: str, status: str = 'ended', *, automatic_multiplayer_refund=True,
                notify_player=True) -> None:
    n = timeutil.now()
    s = lock_session(conn, s['id'])
    if not s or s['status'] not in ('ready', 'active'):
        return
    # A indisponibilidade deve afetar esta venda ou o agente deste console durante a janela vendida.
    # Uma ocorrência curta no fim não comprova que o jogador não poderia ter entrado no início.
    console_failed = False
    console_uncertain = False
    if reason == 'no_show' and not s['first_connected_at']:
        window_end = min(n, s['contract_ends_at'])
        outage = conn.execute('''select (i.started_at <= %s and
                (i.resolved_at is null or i.resolved_at >= %s)) as blocked_entire
            from service_incidents i where i.console_id=%s
              and i.started_at <= %s and (i.resolved_at is null or i.resolved_at >= %s)
              and ((i.kind='console_failure' and i.reservation_id=%s)
                   or (i.kind='agent_offline' and i.reservation_id is null))
              and not exists (select 1 from console_preparations p
                  where p.reservation_id=%s and p.status='ready' and p.ready_at > i.started_at
                    and p.ready_at <= %s)
            order by blocked_entire desc limit 1''',
            (s['contract_starts_at'], window_end, s['console_id'], window_end, s['contract_starts_at'],
             s['reservation_id'], s['reservation_id'], window_end)).fetchone()
        console_failed = bool(outage and outage['blocked_entire'])
        console_uncertain = bool(outage and not outage['blocked_entire'])
        if console_failed:
            reason, status = 'failure', 'ended'
    # Card 422: quem passou no teste de conexão direta e não recebeu vídeo é falha nossa, com devolução.
    direct_failed = (bool(s.get('direct_only_sale')) and reason in ('time_up', 'user_ended', 'no_show', 'failure')
                     and direct_test.never_reached_player(conn, s))
    if direct_failed:
        reason, status = 'failure', 'ended'
    s = close_on_end(conn, s, n, reason)
    s = capacity_compensation.close_on_end(conn, s, n)
    used = used_seconds(conn, s, n)
    changed = conn.execute("""update game_sessions set status=%s, ended_at=%s, end_reason=%s, seconds_used=%s,
                           agent_cleanup_pending=true where id=%s and status in ('ready','active')""",
                           (status, n, reason, max(0, used), s['id'])).rowcount
    if not changed:
        return
    conn.execute("update session_input_tokens set revoked_at=%s, revoke_reason=%s where session_id=%s and revoked_at is null",
                 (n, reason, s['id']))
    conn.execute("update session_connections set disconnected_at=%s, disconnect_reason='session_end' where session_id=%s and disconnected_at is null",
                 (n, s['id']))
    new_res_status = 'no_show' if reason == 'no_show' else 'completed'
    conn.execute('update reservations set status=%s where id=%s and status in (%s,%s)', (new_res_status, s['reservation_id'], 'active', 'confirmed'))
    _event(conn, s['id'], 'ended', {'reason': reason})
    if reason == 'no_show':
        _event(conn, s['id'], 'absence_policy_657', {})
    multiplayer_failure = False
    if reason == 'failure' or s['uncredited_seconds'] > 0:
        r = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
        if r and r.get('player_count', 1) == 2:
            multiplayer_failure = True
            if automatic_multiplayer_refund:
                from . import recovery
                recovery.refund_multiplayer_failure(conn, r)
    if console_failed or console_uncertain:
        _pre_entry_console_incident(conn, s)
    elif reason == 'failure' or s['uncredited_seconds'] > 0:
        incident(conn, s)
    if (direct_failed or console_failed) and (not multiplayer_failure or automatic_multiplayer_refund):
        direct_test.refund_failed_sale(conn, s['reservation_id'], **(
            {'reason': 'Falha do console antes da entrada', 'problem': 'console indisponível antes da entrada',
             'dedupe': 'console-offline-refund'} if console_failed else {}))
    owner_settlements.refresh(conn, s['reservation_id'])
    # Reserva concluída deixa de ocupar a agenda (status fora de OCCUPYING): o restante do intervalo fica livre.
    scheduling.recompute_queue(conn, s['console_id'])
    if reason in ('user_ended', 'admin', 'failure', 'no_show'):
        scheduling.compact_queue(conn, s['console_id'])
    nxt = _continue_with_next(conn, s, n) if reason == 'time_up' else None
    if nxt:
        _event(conn, s['id'], 'continued', {'reservation_id': str(nxt['reservation_id']), 'session_id': str(nxt['id'])})
    r = conn.execute('select r.code, g.title from reservations r join games g on g.id=r.game_id where r.id=%s', (s['reservation_id'],)).fetchone()
    refunded = reason == 'admin' and s.get('forced_end_at') and s['forced_end_at'] <= n
    if not notify_player:
        return
    notifications.notify(conn, str(s['user_id']), 'session_ended', {'jogo': r['title'], 'motivo': 'pagamento estornado' if refunded else {
        'time_up': 'tempo contratado encerrado', 'user_ended': 'encerrada por você', 'admin': 'encerrada pela operação',
        'failure': 'falha operacional', 'no_show': 'ausência'}.get(reason, reason)},
        dedupe=f"session_ended:{s['id']}", link='/sessoes')


def dispatch_agent_cleanup(session_id=None, *, limit=50):
    with tx() as conn:
        rows = conn.execute("""select id from game_sessions where agent_cleanup_pending
                               and (%s::uuid is null or id=%s)
                               and (agent_cleanup_attempt_until is null or agent_cleanup_attempt_until <= clock_timestamp())
                               order by ended_at limit %s""", (session_id, session_id, limit)).fetchall()
    for row in rows:
        try:
            _cleanup_agent(row['id'])
        except Exception:
            log.exception('Falha ao encerrar a conexão da sessão %s', row['id'])
    if session_id is None:   # ciclo do worker
        preparation.alert_stuck_cleanups()


def _cleanup_agent(session_id):
    with tx() as conn:
        hint = conn.execute('select console_id from game_sessions where id=%s', (session_id,)).fetchone()
        if not hint:
            return
        conn.execute('select id from consoles where id=%s for update', (hint['console_id'],))
        busy = conn.execute("""select 1 from console_preparations where console_id in (select public.physical_console_ids(%s))
                               and attempt_until > clock_timestamp()
                               union all select 1 from console_diagnostic_runs where console_id in (select public.physical_console_ids(%s))
                               and status in ('running','cancelling')
                               union all select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and id<>%s
                               and agent_cleanup_attempt_until > clock_timestamp() limit 1""",
                            (hint['console_id'], hint['console_id'], hint['console_id'], session_id)).fetchone()
        if busy:
            return
        s = conn.execute("""update game_sessions
                            set agent_cleanup_attempt_until=clock_timestamp() + interval '60 seconds'
                            where id=%s and agent_cleanup_pending
                              and (agent_cleanup_attempt_until is null or agent_cleanup_attempt_until <= clock_timestamp())
                            returning *""", (session_id,)).fetchone()
        if not s:
            return
        ref = console_ref(conn, s['console_id'])
        ref.settings['control_epoch'] = control_epoch(conn, session_id, server=True)
        agent_audit.record(conn, 'agent.stop.requested', 'game_sessions', session_id,
                           console_id=s['console_id'], reservation_id=s['reservation_id'], session_id=session_id, once=True)
        successor = console_power._busy(conn, s['console_id'], session_id)
        sibling_busy = conn.execute("""select 1 from game_sessions
            where console_id in (select public.physical_console_ids(%s)) and console_id<>%s
              and status in ('ready','active')
            union all select 1 from console_preparations p join reservations r on r.id=p.reservation_id
            where p.console_id in (select public.physical_console_ids(%s)) and p.console_id<>%s
              and (p.attempt_until>clock_timestamp() or (p.status='ready' and r.status='confirmed')) limit 1""",
            (s['console_id'], s['console_id'], s['console_id'], s['console_id'])).fetchone()
        # BUG-0085: na sessão contínua o console segue com o jogo aberto; só o controle da anterior é revogado.
        continued = conn.execute("""select 1 from session_events e
            join game_sessions n on n.id=(e.details->>'session_id')::uuid
            where e.session_id=%s and e.event_type='continued' and n.status in ('ready','active') limit 1""",
            (session_id,)).fetchone()
        standby = not successor and should_standby(conn, ref, s)
        # Reserva futura pode evitar repouso, mas não precisa reter o Uso remoto.
        # O agente preserva uma sessão/preparo pago que já assumiu o hardware.
        keep_connected = bool(successor)
    settings = ref.settings or {}
    requires_confirmation = (
        type(settings.get('central_exclusion_generation')) is int
        or (ref.platform_code == 'PS5' and settings.get('central_exclusion_enabled') is True))
    if ref.method == 'unconfigured' and requires_confirmation:
        return  # Desconfigurar o console não confirma o fechamento da concessão anterior.
    if ref.method != 'unconfigured':
        try:
            adapter = get_adapter(ref.method)
            # Card 419: com a concessão vencida o agente só aceita limpeza, e a revogação é recusada. Ela não
            # pode impedir o stop_stream (que também revoga o controle e é o único que devolve o recibo).
            revoke_error = None
            try:
                revoked = adapter.revoke_input(ref, str(session_id))
                if not (revoked and revoked.ok):   # sem resultado também não é confirmação
                    raise AdapterError('agent_revoke_refused', 'O agente recusou a revogação do controle.')
            except AdapterError as error:
                revoke_error = error
            if not sibling_busy and not continued:
                result = adapter.stop_stream(ref, str(session_id), standby=standby, keep_connected=keep_connected)
                if not result.ok:
                    raise AdapterError('agent_stop_failed', 'O agente não confirmou o encerramento da conexão.')
            elif revoke_error:
                raise revoke_error  # conexão em uso: sem stop, só a revogação confirma esta sessão
        except AdapterError as error:
            with tx() as conn:
                agent_audit.record(conn, 'agent.stop.failed', 'game_sessions', session_id,
                                   console_id=s['console_id'], reservation_id=s['reservation_id'], session_id=session_id,
                                   once=True, reason=error.code)
            if requires_confirmation or error.code not in ('not_implemented', 'not_configured', 'invalid_session'):
                return
    with tx() as conn:
        agent_audit.record(conn, 'agent.stop.finished', 'game_sessions', session_id,
                           console_id=s['console_id'], reservation_id=s['reservation_id'], session_id=session_id, once=True)
        conn.execute("""update game_sessions set agent_cleanup_pending=false, agent_cleanup_attempt_until=null
                        where id=%s and agent_cleanup_attempt_until=%s""",
                     (session_id, s['agent_cleanup_attempt_until']))


def user_end(user, session_id) -> None:
    with tx() as conn:
        s = lock_session(conn, session_id)
        if not s or str(s['user_id']) != user.user_id:
            raise not_found('Sessão não encontrada.')
        end_session(conn, s, 'user_ended')
    dispatch_agent_cleanup(session_id)


def disconnect(user, session_id) -> None:
    with tx() as conn:
        s = conn.execute('select * from game_sessions where id=%s for update', (session_id,)).fetchone()
        if not s or str(s['user_id']) != user.user_id:
            raise not_found('Sessão não encontrada.')
        conn.execute("update session_connections set disconnected_at=%s, disconnect_reason='user_left' where session_id=%s and disconnected_at is null",
                     (timeutil.now(), session_id))
        conn.execute("update session_input_tokens set revoked_at=%s, revoke_reason='disconnected' where session_id=%s and revoked_at is null",
                     (timeutil.now(), session_id))
        _event(conn, session_id, 'disconnected')
        ref = console_ref(conn, s['console_id'])
        ref.settings['control_epoch'] = control_epoch(conn, session_id)
    try:
        get_adapter(ref.method).revoke_input(ref, str(session_id))   # agente corta controle e vídeo desta sessão
    except AdapterError:
        pass  # token já revogado no banco: o servidor continua sendo a autoridade


def _screen_recovery_status(ref, metrics_available):
    if not metrics_available:
        return None
    value = (ref.settings or {}).get('_ps5_screen_recovery')
    return value if value in ('checking', 'reopening', 'failed', 'released', 'confirmed') else None


def session_state(user, session_id) -> dict:
    from ..core.deps import authorize_staff
    with tx() as conn:
        s = conn.execute("""select s.*, r.code, r.minutes, r.starts_at, r.ends_at,
                            r.spectator_broadcast_allowed reservation_broadcast_allowed, g.title, g.slug, c.name console_name,
                            p.code platform_code
                            from game_sessions s join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
                            join consoles c on c.id=s.console_id join platforms p on p.id=c.platform_id where s.id=%s""", (session_id,)).fetchone()
        if not s or (str(s['user_id']) != user.user_id and not user.is_staff):
            raise not_found('Sessão não encontrada.')
        if str(s['user_id']) != user.user_id:
            authorize_staff(user, 'operator', 'GET', '/admin/sessions', require_mfa=True)
        ref = console_ref(conn, s['console_id'])
        live = conn.execute("""select id from session_connections where session_id=%s and disconnected_at is null
                               order by connected_at desc limit 1""", (session_id,)).fetchone()
        cont = conn.execute("""select details from session_events where session_id=%s and event_type='continued'
                               order by created_at desc limit 1""", (session_id,)).fetchone()
        last_outage = conn.execute('''select started_at, ended_at, credited_seconds from session_console_outages
                                      where session_id=%s and ended_at is not null order by started_at desc limit 1''',
                                   (session_id,)).fetchone()
        recovery_available = False
        reopening = bool(s['console_down_since'] and conn.execute('''select 1 from session_events
            where session_id=%s and event_type='console_game_reopening' and details->>'since'=%s''',
            (session_id, s['console_down_since'].isoformat())).fetchone())
        if s['status'] not in ('ready', 'active') and (s['end_reason'] == 'failure' or s['uncredited_seconds'] > 0):
            from . import recovery
            reservation = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
            recovery_available = bool(recovery.eligibility(conn, reservation))
        # Card 475: prazo pendente, ou sessão que terminou por ele.
        forced_end_at = s.get('forced_end_at')
        if forced_end_at and s['status'] not in ('ready', 'active') and not (
                s['end_reason'] == 'admin' and s['ended_at'] >= forced_end_at):
            forced_end_at = None
        forced_end_cause = None
        if forced_end_at:
            payment = forced_end.returned_payment(conn, s['reservation_id'])
            forced_end_cause = 'chargeback' if payment and payment['status'] == 'charged_back' else 'refund'
    n = timeutil.now()
    # Console desativado fica sem método de conexão: a sessão continua legível, só sem métricas (card 587).
    adapter = None
    try:
        adapter = get_adapter(ref.method)
        metrics = adapter.get_metrics(ref, str(session_id)).to_dict()
    except AdapterError:
        metrics = None
    screen_recovery = _screen_recovery_status(ref, metrics is not None) if s['platform_code'] == 'PS5' else None
    return {'id': str(s['id']), 'status': s['status'], 'game': s['title'], 'slug': s['slug'], 'console': s['console_name'],
            'platform_code': s['platform_code'],
            'spectator_broadcast_allowed': s['spectator_broadcast_allowed'] and s['reservation_broadcast_allowed'],
            **({'profile_state': 'interrompida' if s.get('profile_interrupted_at') else None,
                'profile_guard_enabled': True, 'profile_generation': s['profile_generation'],
                'profile_unavailable_since': s['profile_unavailable_since'].isoformat() if s.get('profile_unavailable_since') else None}
               if s.get('profile_guard_enabled') else {}),
            'reservation_code': s['code'], 'reservation_id': str(s['reservation_id']), 'contract_starts_at': s['contract_starts_at'].isoformat(),
            'contract_ends_at': s['contract_ends_at'].isoformat(), 'server_time': n.isoformat(),
            'remaining_seconds': max(0, int((s['contract_ends_at'] - (s['console_down_since'] or n)).total_seconds())) if s['status'] in ('ready', 'active') else 0,
            'console_connection': {'state': ('player_connecting' if s.get('console_agent_video_at') else 'reconnecting') if s['console_down_since'] else ('failed' if s['end_reason'] == 'failure' else 'connected'),
                'had_video': bool(last_outage or (s['first_connected_at'] and not s['console_down_since'])),
                'reopening_game': reopening,
                **({'screen_recovery': screen_recovery} if screen_recovery is not None else {}),
                'since': s['console_down_since'].isoformat() if s['console_down_since'] else None,
                'deadline': (player_video_deadline(s).isoformat() if s.get('console_agent_video_at')
                             else s['console_reconnect_deadline'].isoformat() if s['console_reconnect_deadline'] else None),
                'video_generation': s['console_video_generation'], 'uncredited_seconds': s['uncredited_seconds'],
                'last_reconnect': ({'since': last_outage['started_at'].isoformat(), 'until': last_outage['ended_at'].isoformat(),
                                    'credited_seconds': last_outage['credited_seconds']} if last_outage else None),
                'recovery_available': recovery_available},
            'input_device': s['input_device'], 'simulated': adapter.simulated if adapter else s['adapter_method'] == 'simulated', 'metrics': metrics, 'end_reason': s['end_reason'],
            'forced_end_at': forced_end_at.isoformat() if forced_end_at else None, 'forced_end_cause': forced_end_cause,
            # Sessão contínua: a próxima reserva do jogador já foi liberada; a tela entra nela sozinha.
            'continued_by': cont['details'] if cont else None,
            # Conexão (aba/aparelho) que está com o controle agora: as outras mostram o aviso de transferência.
            'connection_id': str(live['id']) if live else None}


def admin_terminate(conn, session_id, reason: str, compensation: str | None) -> None:
    s = lock_session(conn, session_id)
    if not s:
        raise not_found()
    end_session(conn, s, 'admin' if compensation in (None, 'none') else 'failure',
                automatic_multiplayer_refund=False)
    audit_event(conn, 'session.admin_terminated', 'game_sessions', session_id, reason=reason, details={'compensation': compensation})
