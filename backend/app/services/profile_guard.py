"""Prova F3: nenhuma decisão de tela é inferida pela API; o agente é a fonte."""
import math
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from psycopg.types.json import Jsonb

from ..core import security, timeutil
from ..core.db import audit_event
from ..core.errors import AppError, conflict
from ..gamebridge import AdapterError


def profile_target(row):
    empty = dict(expected_profile_name='', profile_version=None, profile_name_unique=False)
    if (not row or not row.get('is_current') or row.get('version') != row.get('profile_version')
            or row.get('state') not in ('aprovado_para_teste', 'verificado', 'habilitado')
            or not row.get('approved_at') or not row.get('approved_by') or row.get('profile_expired_at')
            or not row.get('display_name')):
        return empty
    attested = (bool(row.get('name_unique_attested_by')) and bool(row.get('name_unique_attested_at'))
                and type(row.get('name_unique_attested_version')) is int
                and row['name_unique_attested_version'] == row['version'])
    return dict(expected_profile_name=row['display_name'], profile_version=row['version'], profile_name_unique=attested)


def profile_identity_target(row):
    """Snapshot aprovado F2, só no canal API -> agente; jamais usa a conta legada."""
    target = dict(protected_identity=True, expected_account_id='')
    if profile_target(row)['profile_version'] is None:
        return target
    from .profile_policy import normalize_account
    try:
        encrypted = row.get('expected_account_enc')
        if not isinstance(encrypted, str) or not encrypted:
            raise ValueError()
        target['expected_account_id'] = normalize_account(security.decrypt(encrypted))
    except (ValueError, TypeError, UnicodeError, InvalidTag, AppError):
        raise conflict('profile_identity_invalid', 'Identidade do perfil inválida. Solicite nova conferência da equipe.') from None
    return target


def valid_proof(check, version, generation, moment, *, max_age=30):
    if (not isinstance(check, dict) or check.get('status') != 'confirmado'
            or type(version) is not int or not 0 < version < 2**63
            or type(generation) is not int or not 0 <= generation < 2**63
            or type(check.get('generation')) is not int or check['generation'] != generation
            or type(check.get('profile_version')) is not int or check['profile_version'] != version):
        return False
    try:
        stamp = datetime.fromisoformat(check['at'])
        if stamp.tzinfo is None:
            return False
        age = (moment - stamp.astimezone(timezone.utc)).total_seconds()
        return age >= 0 and (max_age is None or age <= max_age)
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


def enabled(ref):
    return ref.settings.get('screen_guard_enabled') is True


def preparation_proof(conn, reservation_id, ref, *, active=False):
    row = conn.execute('select profile_check from console_preparations where reservation_id=%s',
                       (reservation_id,)).fetchone()
    check = row['profile_check'] if row else None
    generation = check.get('generation') if isinstance(check, dict) else None
    if not valid_proof(check, ref.settings.get('profile_version'), generation, timeutil.now(),
                       max_age=None if active else 30):
        raise conflict('profile_unconfirmed', 'Aguarde novo preparo seguro do perfil aprovado.')
    return check


def bind_session(ref, s):
    # O contrato da sessão é imutável mesmo se a opção global mudar.
    if s.get('profile_guard_enabled'):
        ref.settings.update(screen_guard_enabled=True, profile_generation=s['profile_generation'],
                            session_profile_version=s['profile_version'], profile_proof_at=s['profile_proof_at'])
    return ref


def require_live(adapter, ref, session_id, *, starting=False):
    if not enabled(ref):
        return
    res = adapter.get_stream_status(ref, session_id)
    data = res.data if isinstance(res.data, dict) else {}
    check = data.get('profile_check')
    expected = ref.settings.get('profile_generation')
    stamp = ref.settings.get('profile_proof_at')
    try:
        same_stamp = isinstance(check, dict) and datetime.fromisoformat(check['at']) == (
            stamp if isinstance(stamp, datetime) else datetime.fromisoformat(stamp))
    except (ValueError, TypeError, KeyError):
        same_stamp = False
    # Também fixa o instante da prova: reinício com contador reutilizado não restaura acesso.
    if (res.simulated or not res.ok or type(data.get('video_generation')) is not int
            or data.get('video_generation') != expected
            or ref.settings.get('session_profile_version', ref.settings.get('profile_version')) != ref.settings.get('profile_version')
            or data.get('screen_state') != 'confirmada'
            or data.get('session_id') not in (('', session_id) if starting else (session_id,))
            or (data.get('session_id') == '' and data.get('session_active') is not False)
            or (not starting and data.get('session_active') is not True)
            or not valid_proof(check, ref.settings.get('profile_version'), expected, timeutil.now(),
                               max_age=30 if starting and data.get('session_active') is not True else None)
            or not same_stamp):
        raise AdapterError('profile_unconfirmed', 'Perfil sem prova válida para esta sessão e geração. Refaça o preparo seguro.')


def require_prepared(adapter, ref, res):
    """O trabalho pode ter terminado numa geração que já foi invalidada pelo runtime."""
    if not enabled(ref) or not res.ok:
        return
    check = res.data.get('profile_check') if isinstance(res.data, dict) else None
    response = adapter.get_stream_status(ref, '')
    status = response.data if isinstance(response.data, dict) else {}
    if (res.simulated or response.simulated or not response.ok or status.get('screen_state') != 'confirmada'
            or status.get('profile_check') != check
            or not valid_proof(check, ref.settings.get('profile_version'), status.get('video_generation'), timeutil.now())):
        raise AdapterError('profile_unconfirmed', 'O preparo não confirmou o perfil na geração atual.')


def apply_status(conn, s, data, observed_at):
    """F4: perfil e mídia compartilham uma única queda, sob o lock da sessão."""
    if not s.get('profile_guard_enabled'):
        return False
    if (not isinstance(data, dict) or data.get('session_id') != str(s['id'])
            or s['status'] not in ('ready', 'active')
            or not data.get('screen_state')
            or (s.get('profile_observed_at') and observed_at <= s['profile_observed_at'])):
        return True
    check = data.get('profile_check')
    generation = data.get('video_generation')
    stamp = observed_at
    if not isinstance(check, dict):
        generation = None  # Contador sem prova não é evidência de uma geração.
    if isinstance(check, dict):
        if (type(generation) is not int or not 0 <= generation < 2**63
                or type(check.get('generation')) is not int or check['generation'] != generation
                or type(check.get('profile_version')) is not int or check['profile_version'] != s['profile_version']):
            return True
        try:
            stamp = datetime.fromisoformat(check['at'])
            if stamp.tzinfo is None or stamp > observed_at:
                return True
        except (ValueError, TypeError, KeyError):
            return True
        # Reinício com contador menor é tratado apenas pela consulta dirigida da API.
        if (generation < max(s['profile_generation'], s['profile_generation_floor'])
                or stamp < max(s['profile_proof_at'], s.get('profile_check_at') or s['profile_proof_at'])):
            return True
    confirmed = (data.get('screen_state') == 'confirmada' and
                 valid_proof(check, s['profile_version'], generation, observed_at, max_age=None))
    same = confirmed and generation == s['profile_generation'] and stamp == s['profile_proof_at']
    fresh = (confirmed and generation >= s['profile_generation_floor']
             and generation > max(s['profile_generation'], s.get('profile_interruption_generation') or s['profile_generation'])
             and (not s.get('profile_check_at') or stamp > s['profile_check_at'])
             and stamp > max(s['profile_proof_at'], s.get('profile_interrupted_at') or s['profile_proof_at']))
    available = confirmed and (same and not s.get('profile_interrupted_at') or fresh)
    conn.execute('update game_sessions set profile_observed_at=%s,profile_check_at=greatest(profile_check_at,%s) where id=%s',
                 (observed_at, stamp if isinstance(check, dict) else None, s['id']))
    if available and type(data.get('streaming')) is not bool:
        return True  # Heartbeat de perfil não afirma presença nem ausência de vídeo.
    if not available and not s.get('profile_interrupted_at'):
        since = max(stamp, s['first_connected_at'] or s['contract_starts_at'], s['contract_starts_at'])
        floor = max(s['profile_generation'], generation if type(generation) is int else 0)
        s = conn.execute('''update game_sessions set profile_interrupted_at=%s,
                        profile_unavailable_since=%s,profile_interruption_generation=%s where id=%s returning *''',
                         (since, since, floor, s['id'])).fetchone()
        conn.execute("""update session_input_tokens set revoked_at=%s,revoke_reason='profile_interrupted'
                        where session_id=%s and revoked_at is null""", (observed_at, s['id']))
        details = {'generation': generation, 'profile_version': s['profile_version'], 'since': since.isoformat()}
        conn.execute('insert into session_events(session_id,event_type,details) values (%s,%s,%s)',
                     (s['id'], 'profile_interrupted', Jsonb(details)))
        audit_event(conn, 'profile.session_interrupted', 'game_sessions', s['id'], details=details)
        from .preparation import notify_staff
        from . import notifications
        notify_staff(conn, 'staff_profile_interrupted', {},
                     dedupe=f"profile_interrupted:{s['id']}:{since.isoformat()}", link='/admin/sessoes')
        owner = conn.execute('select owner_user_id from consoles where id=%s', (s['console_id'],)).fetchone()
        if owner and owner['owner_user_id']:
            notifications.notify(conn, str(owner['owner_user_id']), 'owner_profile_interrupted', {},
                dedupe=f"owner_profile_interrupted:{s['id']}:{since.isoformat()}", link='/notificacoes')
    if not available and type(generation) is int and 0 <= generation < 2**63:
        conn.execute('update game_sessions set profile_generation_floor=greatest(profile_generation_floor,%s) where id=%s',
                     (generation, s['id']))
    # Uma prova antiga não encerra nem mesmo uma queda que começou só por falta de vídeo.
    streaming = available and data.get('streaming') is True and (
        not s.get('console_down_since') or fresh or bool(s.get('console_agent_video_at')))
    from .settings_store import get_settings
    error_guard = get_settings(conn).get('console_error_guard_enabled') is True
    if not error_guard and streaming and (fresh or same) and isinstance(data.get('outages'), list):
        from .console_reconnect import apply_guarded_history, screen_kwargs
        apply_guarded_history(conn, s, data['outages'], observed_at, **screen_kwargs(data))
        s = conn.execute('select * from game_sessions where id=%s', (s['id'],)).fetchone()
        if s['status'] != 'active':
            return True
    if fresh and streaming:
        s = conn.execute('''update game_sessions set profile_generation=%s,profile_proof_at=%s,
                            profile_interrupted_at=null,profile_unavailable_since=null,profile_interruption_generation=null,
                            profile_generation_floor=%s where id=%s returning *''',
                         (generation, stamp, generation, s['id'])).fetchone()
        conn.execute('update console_preparations set profile_check=%s where reservation_id=%s',
                     (Jsonb(check), s['reservation_id']))
    if not error_guard and s['status'] == 'active' and s['first_connected_at']:
        from .console_reconnect import _apply_status
        seconds = data.get('seconds_without_video', 0)
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 <= seconds <= 86400:
            seconds = 0
        if s.get('profile_unavailable_since'):
            seconds = max(seconds, (observed_at - s['profile_unavailable_since']).total_seconds())
        _apply_status(s['id'], {'session_id': str(s['id']), 'session_active': True,
            'streaming': streaming, 'seconds_without_video': seconds,
            'last_video_age_seconds': data.get('last_video_age_seconds', 0),
            'ps5_screen_recovery': data.get('ps5_screen_recovery')}, observed_at, existing_conn=conn)
    return True
