"""Prova F3: nenhuma decisão de tela é inferida pela API; o agente é a fonte."""
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import audit_event
from ..core.errors import conflict
from ..gamebridge import AdapterError


def profile_target(row):
    empty = dict(expected_profile_name='', profile_version=None, profile_name_unique=False)
    if (not row or not row.get('is_current') or row.get('version') != row.get('profile_version')
            or row.get('state') not in ('aprovado_para_teste', 'verificado', 'habilitado')
            or not row.get('approved_at') or not row.get('approved_by') or row.get('profile_expired_at')
            or not row.get('display_name')):
        return empty
    return dict(expected_profile_name=row['display_name'], profile_version=row['version'], profile_name_unique=True)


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
    """Retorna True para sessões F3, evitando a reposição/reabertura automática da F4."""
    if not s.get('profile_guard_enabled'):
        return False
    if (not isinstance(data, dict) or data.get('session_id') != str(s['id'])
            or data.get('screen_state') != 'interrompida' or s.get('profile_interrupted_at')):
        return True
    check = data.get('profile_check')
    generation = data.get('video_generation')
    if (not isinstance(check, dict) or type(generation) is not int or not 0 <= generation < 2**63
            or type(check.get('generation')) is not int or type(check.get('profile_version')) is not int
            or generation < s['profile_generation'] or check.get('generation') != generation
            or check.get('profile_version') != s['profile_version']):
        return True
    try:
        stamp = datetime.fromisoformat(check['at'])
        if stamp.tzinfo is None or stamp > observed_at or stamp < s['profile_proof_at']:
            return True
    except (ValueError, TypeError, KeyError):
        return True
    conn.execute('''update game_sessions set profile_interrupted_at=%s,
                    profile_unavailable_since=%s where id=%s''', (stamp, stamp, s['id']))
    conn.execute("""update session_input_tokens set revoked_at=%s,revoke_reason='profile_interrupted'
                    where session_id=%s and revoked_at is null""", (observed_at, s['id']))
    details = {'generation': generation, 'profile_version': s['profile_version'], 'since': stamp.isoformat()}
    conn.execute('insert into session_events(session_id,event_type,details) values (%s,%s,%s)',
                 (s['id'], 'profile_interrupted', Jsonb(details)))
    audit_event(conn, 'profile.session_interrupted', 'game_sessions', s['id'], details=details)
    from .preparation import notify_staff
    notify_staff(conn, 'staff_incident', {'incidente': 'Sessão interrompida pela proteção de perfil',
                 'detalhe': 'Verifique o console e volte ao perfil cadastrado. Acesso bloqueado; nenhum jogo foi fechado.'},
                 dedupe=f"profile_interrupted:{s['id']}", link='/admin/sessoes')
    return True
