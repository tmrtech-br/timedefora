"""MEL-0039: vigência lógica da candidata 2.1, sem publicar documentos históricos."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta
from uuid import UUID

from ..core import timeutil
from ..core.errors import conflict, forbidden, unprocessable
from .settings_store import get_settings

VERSION = '2.1'
SETTING_KEYS = {'owner_terms_v21_enabled', 'owner_terms_v21_starts_at', 'owner_terms_v21_notice_at'}
# Namespace exclusivo, compartilhado por aceite/venda e exclusivo para publicação/configuração.
LOCK_ID = 390021


def acceptance_required():
    return forbidden('Aceite a versão vigente dos termos do proprietário para continuar',
                     code='owner_terms_outdated')


def require_current_acceptance(conn, user_id):
    """Usa a mesma vigência lógica do texto exibido no portal, sob trava compartilhada."""
    lock(conn)
    terms = document(conn)
    if not terms or not conn.execute(
            "select 1 from policy_acceptances where user_id=%s and policy_id=%s and context='owner_enrollment'",
            (user_id, terms['id'])).fetchone():
        raise acceptance_required()


def lock(conn, *, exclusive=False):
    fn = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
    conn.execute(f'select {fn}(%s)', (LOCK_ID,))


def _date(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError()
        return result
    except (ValueError, TypeError):
        raise unprocessable('invalid_owner_terms_schedule', 'Informe data e hora com fuso para aviso e início do termo.')


def rollout(settings, now):
    if settings.get('owner_terms_v21_enabled') is not True:
        return None
    start = _date(settings.get('owner_terms_v21_starts_at'))
    notice = _date(settings.get('owner_terms_v21_notice_at'))
    if start - notice < timedelta(days=30):
        raise unprocessable('invalid_owner_terms_schedule', 'O aviso deve anteceder a vigência em pelo menos 30 dias.')
    return {'version': VERSION, 'starts_at': start, 'notice_at': notice, 'active': now >= start}


def document(conn):
    plan = rollout(get_settings(conn), timeutil.now())
    if plan and plan['active']:
        row = conn.execute("select id, version, title, body, published_at from policy_documents "
                           "where kind='owner_terms' and version=%s and not requires_legal_review", (VERSION,)).fetchone()
        if row:
            return {**row, 'published_at': plan['starts_at']}
        raise conflict('owner_terms_unavailable', 'Termo agendado indisponível. Fale com o suporte.')
    return conn.execute("select id, version, title, body, published_at from policy_documents "
                        "where kind='owner_terms' and is_current").fetchone()


def notice(conn):
    plan = rollout(get_settings(conn), timeutil.now())
    return plan if plan and timeutil.now() >= plan['notice_at'] else None


def fingerprint(terms):
    value = json.dumps([str(terms['id']), terms['version'], terms.get('title', ''), terms['body']], ensure_ascii=False)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def confirm_text(terms, digest):
    if not digest or not hmac.compare_digest(fingerprint(terms), digest):
        raise conflict('outdated_terms', 'O texto dos termos mudou. Recarregue e confirme novamente todas as cláusulas.')


def sale_policy_id(conn):
    plan = rollout(get_settings(conn), timeutil.now())
    if not plan or not plan['active']:
        # A 2.4 só é considerada após publicação explícita da candidata revisada.
        terms = conn.execute("select id from policy_documents where kind='owner_terms' and version='2.4' "
                             "and is_current and not requires_legal_review").fetchone()
        return terms['id'] if terms else None
    terms = conn.execute("select id from policy_documents where kind='owner_terms' and version=%s "
                         "and not requires_legal_review", (VERSION,)).fetchone()
    # Ausência de candidata bloqueia apenas inventário de terceiros, nunca o da Plataforma.
    return terms['id'] if terms else UUID(int=0)


def require_sale_acceptance(conn, owner_id):
    """Revalidar imediatamente antes de criar uma reserva; nunca na confirmação de pagamento."""
    if owner_id is None:
        return
    policy_id = sale_policy_id(conn)
    if policy_id is not None and not conn.execute(
            "select 1 from policy_acceptances where user_id=%s and policy_id=%s and context='owner_enrollment'",
            (owner_id, policy_id)).fetchone():
        raise conflict('owner_terms_required', 'Proprietário com aceite pendente. Escolha outro console.')


def validate_setting(conn, key, value):
    """Executar sob lock exclusivo, antes de gravar a configuração."""
    if key not in SETTING_KEYS:
        return
    if key == 'owner_terms_v21_notice_at':
        raise unprocessable('notice_managed', 'A data do aviso é registrada automaticamente ao habilitar ou reagendar.')
    settings = get_settings(conn)
    if key == 'owner_terms_v21_starts_at' and value:
        _date(value)
    if settings[key] == value:
        return
    settings[key] = value
    if settings['owner_terms_v21_enabled'] is not True:
        return
    now = timeutil.now()
    settings['owner_terms_v21_notice_at'] = now.isoformat()
    rollout(settings, now)
    candidate = conn.execute("select 1 from policy_documents where kind='owner_terms' and version=%s "
                             "and not is_current and not requires_legal_review", (VERSION,)).fetchone()
    if not candidate:
        raise conflict('owner_terms_review_required', 'Revise a candidata 2.1 antes de habilitar o aviso e a vigência.')
    from psycopg.types.json import Jsonb
    conn.execute("insert into global_settings(key,value) values ('owner_terms_v21_notice_at',%s) "
                 "on conflict(key) do update set value=excluded.value", (Jsonb(now.isoformat()),))
