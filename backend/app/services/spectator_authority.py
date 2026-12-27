"""Database-backed spectator authority. All HTTP media paths retain review gate.

No cached settings, local tokens or caller-supplied console/session identities.
The connection must be in a transaction; no network operation inside this module.
"""
from hashlib import sha256
import secrets
from uuid import uuid4

from .spectators import Denied, has_current_consent


# Compatibilidade durante o deploy: coluna ausente mantém o contrato legado;
# coluna presente e NULL nunca concede acesso sem confirmação do agente.
_MEDIA_GENERATION_SQL = """(case when to_jsonb(s) ? 'agent_video_generation'
    then (to_jsonb(s)->>'agent_video_generation')::bigint
    else s.console_video_generation end)"""


# Shared by admission and every HTTP revalidation; they differ only in the preparation rule.
_ELIGIBLE_SQL = '''select r.id reservation_id,r.user_id,c.physical_device_id,
        s.id session_id,s.console_id,s.console_video_generation media_generation,
        (playing.spectator_broadcast_allowed and s.spectator_broadcast_allowed) broadcast_allowed,s.contract_ends_at,
        playing.id playing_reservation_id, playing.user_id playing_user_id,
        clock_timestamp() instant
        from reservations r join users u on u.id=r.user_id
        join consoles c on c.id=r.console_id
        join platforms p on p.id=c.platform_id and p.code='PS5'
        join consoles pc on pc.physical_device_id=c.physical_device_id
        join platforms pp on pp.id=pc.platform_id and pp.code='PS5'
        join game_sessions s on s.console_id=pc.id
        join reservations playing on playing.id=s.reservation_id
        join users player on player.id=s.user_id
        where r.id=%s and r.user_id=%s and r.mode='queue' and r.status='confirmed'
          and c.deleted_at is null and pc.deleted_at is null
          and u.status='active' and u.deleted_at is null
          and player.status='active' and player.deleted_at is null
          and r.starts_at>clock_timestamp() and r.ends_at>clock_timestamp()
          and playing.game_id=r.game_id and playing.status='active'
          and s.user_id<>r.user_id and s.status='active'
          and s.contract_starts_at<=clock_timestamp() and s.contract_ends_at>clock_timestamp()
          and not exists (select 1 from console_preparations prep
            join consoles cp on cp.id=prep.console_id
            where cp.physical_device_id=c.physical_device_id and (PREPARATION_BLOCKS))
        order by s.id limit 1'''
_ELIGIBLE_SQL = _ELIGIBLE_SQL.replace('s.console_video_generation', _MEDIA_GENERATION_SQL)

_LIVE_RESERVATION = """exists (select 1 from reservations pr where pr.id=prep.reservation_id
    and pr.status not in ('cancelled','completed','expired','no_show','refunded'))"""
# Console pronto para outra reserva (a da partida em curso fica 'ready' durante o jogo).
_READY_ELSEWHERE = """prep.status='ready' and prep.reservation_id<>playing.id and exists (
    select 1 from reservations pr where pr.id=prep.reservation_id and pr.status in ('confirmed','active'))"""
# Admissão: qualquer preparo pendente nega. Órfão de reserva encerrada não bloqueia,
# salvo tentativa do agente em voo.
_BLOCKS_ADMISSION = f"""(prep.status='pending'
    and (prep.attempt_until>clock_timestamp() or not exists (
      select 1 from reservations pr where pr.id=prep.reservation_id
        and pr.status in ('cancelled','completed','expired','no_show','refunded'))))
    or ({_READY_ELSEWHERE})"""
# Concessão existente: só ocupação efetiva ou preparo do próprio espectador. Preparo
# inerte de outra pessoa não derruba quem já assiste.
_BLOCKS_REVALIDATION = f"""(prep.status='pending' and prep.attempt_until>clock_timestamp())
    or (prep.status='pending' and {_LIVE_RESERVATION} and r.user_id=(
      select pr.user_id from reservations pr where pr.id=prep.reservation_id))
    or ({_READY_ELSEWHERE})"""
_REVALIDATION_SQL = _ELIGIBLE_SQL.replace('PREPARATION_BLOCKS', _BLOCKS_REVALIDATION)
_ELIGIBLE_SQL = _ELIGIBLE_SQL.replace('PREPARATION_BLOCKS', _BLOCKS_ADMISSION)


def confirm_generation(conn, session, data, observed_at):
    """Status autenticado da sessão exata; chamador detém o lock da sessão.

    A época de ACK/quedas do jogador permanece independente. Reinício com
    contador menor exige nova sessão, nunca ressuscita uma geração antiga.
    """
    if ('agent_video_generation' not in session or session['status'] not in ('ready', 'active')
            or not isinstance(data, dict) or data.get('session_id') != str(session['id'])
            or data.get('session_active') is not True or data.get('streaming') is not True
            or data.get('media_readiness_v1') is not True):
        return
    generation = data.get('video_generation')
    previous = session.get('agent_video_generation')
    stamp = session.get('agent_video_observed_at')
    # spectator_grants.media_generation usa integer; exceder o contrato nega.
    if (type(generation) is not int or not 0 <= generation < 2**31
            or (previous is not None and generation < previous)
            or (stamp is not None and observed_at <= stamp)):
        return
    conn.execute('''update game_sessions set agent_video_generation=%s,
        agent_video_observed_at=%s where id=%s''', (generation, observed_at, session['id']))


def settings(conn):
    rows = conn.execute("""select key,value from global_settings
        where key in ('spectator_mode_enabled','spectator_console_ids','spectator_max_per_console',
                      'screen_guard_enabled','spectator_requires_screen_guard')
        for share""").fetchall()
    values = {'spectator_mode_enabled': False, 'spectator_console_ids': [], 'spectator_max_per_console': 1,
              'screen_guard_enabled':False, 'spectator_requires_screen_guard':True}
    values.update({r['key']: r['value'] for r in rows})
    return values


def eligible(conn, user_id, reservation_id, *, lock=False):
    # Resolve the physical device on the server, then serialize all admissions on it.
    device = conn.execute('''select c.physical_device_id from reservations r
        join consoles c on c.id=r.console_id where r.id=%s and r.user_id=%s''',
        (reservation_id, user_id)).fetchone()
    if not device:
        raise Denied('Spectator unavailable')
    if lock:
        # Desligado não trava nada. Leitura sem trava; settings() confirma abaixo.
        enabled = conn.execute(
            "select value from global_settings where key='spectator_mode_enabled'").fetchone()
        if not enabled or enabled['value'] is not True:
            raise Denied('Spectator unavailable')
        # Consoles antes do aparelho, como reserva e preparo. As travas fracas convivem com
        # FKs e com quem grava o aparelho e depois o console (invalidate_profile_device).
        conn.execute('''select id from consoles where physical_device_id=%s
                     order by id for key share''', (device['physical_device_id'],)).fetchall()
        conn.execute('select id from physical_console_devices where id=%s for no key update',
                     (device['physical_device_id'],))
    suffix = ' for share of r,u,c,s,playing,player' if lock else ''
    row = conn.execute(_ELIGIBLE_SQL + suffix, (reservation_id, user_id)).fetchone()
    if (not row or row['media_generation'] is None or
            row['physical_device_id'] != device['physical_device_id']):
        raise Denied('Spectator unavailable')
    cfg = settings(conn)
    if (cfg['spectator_mode_enabled'] is not True or
            (cfg['spectator_requires_screen_guard'] is not False and cfg['screen_guard_enabled'] is not True) or
            str(row['console_id']) not in cfg['spectator_console_ids']):
        raise Denied('Spectator unavailable')
    if (row['broadcast_allowed'] and cfg['spectator_requires_screen_guard'] is False and
            not has_current_consent(conn, row['playing_reservation_id'], row['playing_user_id'], '2:unguarded')):
        row = {**row, 'broadcast_allowed': False}
    return row, cfg


def issue(conn, user_id, reservation_id, attempt_id=None):
    # no key update: serializa abas do mesmo usuário sem bloquear FKs para users.
    conn.execute('select id from users where id=%s for no key update', (user_id,))
    row, cfg = eligible(conn, user_id, reservation_id, lock=True)
    if row['broadcast_allowed'] is not True:
        raise Denied('Spectator unavailable')
    # Cross-console user lock prevents racing browser tabs from getting two grants.
    attempt_id = attempt_id or uuid4()
    conn.execute('''insert into spectator_attempts(id,user_id,reservation_id) values(%s,%s,%s)
        on conflict do nothing''', (attempt_id,user_id,reservation_id))
    attempt = conn.execute('select * from spectator_attempts where id=%s for update', (attempt_id,)).fetchone()
    if (attempt['cancelled'] or str(attempt['user_id']) != str(user_id) or
            str(attempt['reservation_id']) != str(reservation_id)):
        raise Denied('Spectator unavailable')
    limit = cfg['spectator_max_per_console']
    if type(limit) is not int or not 1 <= limit <= 50:
        raise Denied('Spectator unavailable')
    count = conn.execute('''select count(*) n from spectator_grants
        where physical_device_id=%s and revoked_at is null and expires_at>clock_timestamp()''',
        (row['physical_device_id'],)).fetchone()['n']
    recent = conn.execute('''select 1 from spectator_grants where user_id=%s and
        (created_at>clock_timestamp()-interval '10 seconds' or
         (revoked_at is null and expires_at>clock_timestamp())) limit 1''', (user_id,)).fetchone()
    if count >= limit or recent:
        raise Denied('Spectator unavailable')
    token = secrets.token_urlsafe(32)
    grant = conn.execute('''insert into spectator_grants(id,token_hash,user_id,reservation_id,
        console_id,physical_device_id,session_id,media_generation,created_at,expires_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,least(%s+interval '60 seconds',%s)) returning *''',
        (attempt_id,sha256(token.encode()).hexdigest(), user_id, reservation_id, row['console_id'],
         row['physical_device_id'], row['session_id'], row['media_generation'], row['instant'],
         row['instant'], row['contract_ends_at'])).fetchone()
    return token, grant


def validate(conn, user_id, reservation_id, token):
    if not isinstance(token, str) or not 32 <= len(token) <= 128:
        raise Denied('Spectator unavailable')
    grant = _current_grant(conn, user_id, reservation_id, sha256(token.encode()).hexdigest())
    if not grant:
        raise Denied('Spectator unavailable')
    return grant


def watching(conn, user_id, reservation_id):
    """Há concessão viva que a revalidação aceita? Só para a visão da sala; não autoriza mídia."""
    return _current_grant(conn, user_id, reservation_id) is not None


def _current_grant(conn, user_id, reservation_id, token_hash=None):
    # A remote DB previously cost 4-5 sequential round trips per validation,
    # twice per renew, consuming the agent's two-second lease. Resolve the same
    # authority in one statement, including current consent and locked settings.
    grant = conn.execute('''with candidate as (''' + _REVALIDATION_SQL + '''),
        locked_settings as materialized (select key,value from global_settings
            where key in ('spectator_mode_enabled','spectator_console_ids',
                          'screen_guard_enabled','spectator_requires_screen_guard') for share),
        config as (select coalesce(jsonb_object_agg(key,value),'{}'::jsonb) cfg from locked_settings)
        select g.*,e.broadcast_allowed,
          g.expires_at<clock_timestamp()+interval '30 seconds' renewal_due
        from candidate e join spectator_grants g
          on g.console_id=e.console_id and g.physical_device_id=e.physical_device_id
          and g.session_id=e.session_id and g.media_generation=e.media_generation
        cross join config
        where g.token_hash=coalesce(%s,g.token_hash) and g.user_id=%s and g.reservation_id=%s
          and g.revoked_at is null and g.expires_at>clock_timestamp()
          and e.broadcast_allowed is true
          and coalesce(cfg->'spectator_mode_enabled','false'::jsonb)='true'::jsonb
          and jsonb_typeof(cfg->'spectator_console_ids')='array'
          and (cfg->'spectator_console_ids') ? e.console_id::text
          and (cfg->'spectator_requires_screen_guard'='false'::jsonb
               or cfg->'screen_guard_enabled'='true'::jsonb)
          and (cfg->'spectator_requires_screen_guard' is distinct from 'false'::jsonb
               or (select a.details->'allowed'='true'::jsonb
                          and a.details->>'consent_version'='2:unguarded'
                   from audit_logs a where a.source='app' and a.action='spectator.preference'
                     and a.table_name='reservations' and a.record_id=e.playing_reservation_id::text
                     and a.actor_user_id=e.playing_user_id order by a.id desc limit 1))''',
        (reservation_id, user_id, token_hash, user_id, reservation_id)).fetchone()
    return grant if grant and grant.get('broadcast_allowed') is True else None


def extend(conn, grant_id):
    """Renova a janela de 60 s. Chamar só após validate(), na mesma transação,
    e só quando ela indicar `renewal_due`: cada ida ao banco gasta a lease de 2 s.

    Nunca ressuscita concessão revogada ou vencida, nem passa do fim do contrato
    do jogador ou do início da vez do espectador. `created_at` desliza junto para
    respeitar o limite de 60 s da tabela; o início original fica em
    spectator_attempts, com o mesmo id.
    """
    conn.execute('''update spectator_grants g set created_at=n.t,
          expires_at=least(n.t+interval '60 seconds', s.contract_ends_at, r.starts_at)
        from (select statement_timestamp() t) n, game_sessions s, reservations r
        where g.id=%s and s.id=g.session_id and r.id=g.reservation_id
          and g.revoked_at is null and g.expires_at>n.t
          and least(s.contract_ends_at, r.starts_at)>n.t''', (grant_id,))


def denial_reason(conn, user_id, reservation_id, token):
    """Best-effort observation after denial; never grants or changes authority.

    A concurrent state change may affect this later snapshot. Only fixed reason
    codes leave this function, never the token, identifiers or database content.
    """
    if not isinstance(token, str) or not 32 <= len(token) <= 128:
        return 'token_invalido'
    row = conn.execute('''with matching_grant as (
        select * from spectator_grants where token_hash=%s and user_id=%s and reservation_id=%s),
        config as (select coalesce(jsonb_object_agg(key,value),'{}'::jsonb) cfg from global_settings
            where key='spectator_requires_screen_guard')
        select case
          when g.id is null then 'grant_ausente'
          when g.revoked_at is not null then 'grant_revogado'
          when g.expires_at<=clock_timestamp() then 'grant_expirado'
          when r.status<>'confirmed' or r.mode<>'queue' or r.starts_at<=clock_timestamp()
            or r.ends_at<=clock_timestamp() then 'janela_reserva'
          when s.id is null or s.status<>'active' or s.contract_starts_at>clock_timestamp()
            or s.contract_ends_at<=clock_timestamp() then 'janela_sessao'
          when s.console_id<>g.console_id or MEDIA_GENERATION is distinct from g.media_generation
            then 'vinculo_sessao'
          when (s.spectator_broadcast_allowed and playing.spectator_broadcast_allowed) is not true
            then 'consentimento_revogado'
          when cfg->'spectator_requires_screen_guard'='false'::jsonb and
            (select a.details->'allowed'='true'::jsonb and a.details->>'consent_version'='2:unguarded'
             from audit_logs a where a.source='app' and a.action='spectator.preference'
               and a.table_name='reservations' and a.record_id=s.reservation_id::text
               and a.actor_user_id=s.user_id order by a.id desc limit 1) is not true
            then 'consentimento_ausente'
          else 'elegibilidade_ou_configuracao' end reason
        from (values(1)) seed(n) left join matching_grant g on true
        left join reservations r on r.id=g.reservation_id
        left join game_sessions s on s.id=g.session_id
        left join reservations playing on playing.id=s.reservation_id cross join config'''
        .replace('MEDIA_GENERATION', _MEDIA_GENERATION_SQL),
        (sha256(token.encode()).hexdigest(),user_id,reservation_id)).fetchone()
    reason = row.get('reason') if row else None
    allowed = {'grant_ausente','grant_revogado','grant_expirado','janela_reserva','janela_sessao',
               'vinculo_sessao','consentimento_revogado','consentimento_ausente','elegibilidade_ou_configuracao'}
    return reason if reason in allowed else 'diagnostico_indisponivel'


def revoke(conn, user_id, reservation_id, attempt_id=None):
    if attempt_id is not None:
        conn.execute('''insert into spectator_attempts(id,user_id,reservation_id,cancelled) values(%s,%s,%s,true)
            on conflict (id) do update set cancelled=true where spectator_attempts.user_id=excluded.user_id
            and spectator_attempts.reservation_id=excluded.reservation_id''', (attempt_id,user_id,reservation_id))
    conn.execute('''update spectator_grants set revoked_at=clock_timestamp(),revoke_reason='viewer_closed'
        where user_id=%s and reservation_id=%s and revoked_at is null
        and (%s::uuid is null or id=%s)''', (user_id, reservation_id, attempt_id, attempt_id))


def before_prepare(conn, console_id):
    conn.execute('''update spectator_grants set revoked_at=clock_timestamp(),revoke_reason='preparation'
        where physical_device_id=(select physical_device_id from consoles where id=%s)
        and revoked_at is null''', (console_id,))


def metrics(conn):
    from .spectators import REVIEW_APPROVED
    row=conn.execute('''select count(*) filter (where revoked_at is null and expires_at>clock_timestamp()) active,
        count(*) filter (where revoked_at is not null) revoked from spectator_grants''').fetchone()
    pending=conn.execute('select count(*) n from spectator_revocations where delivered_at is null').fetchone()['n']
    return {**row, 'pending_revocations':pending, 'production_block':None if REVIEW_APPROVED else 'privacy_not_proven'}
