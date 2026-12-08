"""Documentos legais: troca os marcadores do texto pelos Parâmetros atuais (empresa, percentuais e prazos)."""
from .owner_payouts import PAYOUT_DELAY
from .settings_store import get_settings
from hashlib import sha256
import json
from psycopg.types.json import Jsonb
from ..core import timeutil
from ..core.db import insert, one
from ..core.errors import conflict

CONNECTION_POLICY_VERSION = 'MEL-0015-v1-minuta'


def checkout_connection_policy(conn):
    st = get_settings(conn)
    if st.get('checkout_connection_consent_enabled') is not True:
        return None
    doc = one(conn, "select id, version, title, body from policy_documents where kind='cancellation' and version=%s",
              (CONNECTION_POLICY_VERSION,))
    if not doc:
        raise conflict('connection_policy_unavailable', 'Consentimento indisponível. Contate o suporte.')
    requirements = {key: st[key] for key in ('min_download_mbps', 'max_rtt_ms', 'max_jitter_ms')}
    body = doc['body']
    for key, value in requirements.items():
        body = body.replace('{' + key + '}', str(value))
    # Vincula o aceite ao texto e aos parâmetros efetivamente exibidos.
    snapshot = json.dumps({'body': body, 'requirements': requirements}, sort_keys=True, ensure_ascii=False)
    version = doc['version'] + ':' + sha256(snapshot.encode()).hexdigest()
    return {**doc, 'body': body, 'version': version, 'requirements': requirements}


def connection_result(network, requirements):
    """Referência autodeclarada, nunca prova de causalidade ou decisão de estorno."""
    if not network:
        return 'nao_feito'
    if network.get('status') == 'inconclusive':
        return 'inconclusivo'
    if network.get('status') == 'poor':
        return 'alto'
    values = [network.get(k) for k in ('download_mbps', 'rtt_ms', 'jitter_ms')]
    if network.get('status') != 'good' or any(v is None for v in values):
        return 'inconclusivo'
    download, rtt, jitter = values
    return 'alto' if (download < requirements['min_download_mbps'] or rtt > requirements['max_rtt_ms']
                      or jitter > requirements['max_jitter_ms']) else 'ok'


def cancellation_accepted(conn, user_id: str) -> bool:
    """MEL-0126: a conta já aceitou a versão vigente (no cadastro ou numa reserva anterior)."""
    return one(conn, """select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                        where a.user_id=%s and d.kind='cancellation' and d.is_current limit 1""", (user_id,)) is not None


def accept_checkout_connection(conn, reservation, acceptance):
    policy = checkout_connection_policy(conn)
    if policy is None:
        return
    if not acceptance or acceptance.get('accepted') is not True or acceptance.get('version') != policy['version']:
        raise conflict('connection_consent_required', 'Leia e aceite a versão atual dos requisitos de conexão antes do pagamento.')
    insert(conn, 'policy_acceptances', {
        'user_id': reservation['user_id'], 'reservation_id': reservation['id'],
        'policy_id': policy['id'], 'context': 'checkout', 'accepted_at': timeutil.now(),
        'connection_evidence': Jsonb({
            'version': policy['version'], 'body': policy['body'], 'requirements': policy['requirements'],
            'result': connection_result(acceptance.get('connection_test', reservation.get('client_network_test')),
                                        policy['requirements']),
            'client_reported': True,
        }),
    })


def _pct(bps: int) -> str:
    value = bps / 100
    return (f'{value:.0f}' if value == int(value) else f'{value:.2f}'.replace('.', ',')) + '%'


def variables(conn) -> dict[str, str]:
    st = get_settings(conn)
    share = int(st.get('owner_share_bps') or 0)
    doc = str(st.get('company_document') or '').strip()
    address = str(st.get('company_address') or '').strip()
    minutes = int(PAYOUT_DELAY.total_seconds() // 60)
    return {
        '{empresa}': str(st.get('company_legal_name') or 'timedefora').strip(),
        '{empresa_documento}': f', inscrita no CNPJ/CPF {doc}' if doc else '',
        '{empresa_endereco}': f', com sede em {address}' if address else '',
        '{email_suporte}': str(st.get('support_email') or '').strip() or 'o Suporte do site (timedefora.com.br/suporte)',
        '{parcela_proprietario}': _pct(share),
        '{parcela_plataforma}': _pct(10000 - share),
        '{prazo_repasse}': f'{minutes} minutos',
        '{antecedencia_reembolso}': str(st.get('cancel_full_refund_min_minutes_before')),
        '{tempo_pagamento}': str(st.get('hold_minutes')),
    }


def render(conn, text: str) -> str:
    for key, value in variables(conn).items():
        text = text.replace(key, value)
    return text.strip()


def sections(body: str) -> list[str]:
    """Títulos das cláusulas ("## ...") — no termo do proprietário, cada uma exige aceite."""
    return [line[3:].strip() for line in body.splitlines() if line.startswith('## ')]


def terms_pending(conn, user_id: str) -> bool:
    """True somente se a conta for Google sem senha e não tiver aceite das versões vigentes de termos e privacidade."""
    google_only = conn.execute(
        """select 1 from users u
           join linked_accounts l on l.user_id=u.id
           where u.id=%s and u.password_hash is null and u.deleted_at is null
             and l.provider='google' and l.unlinked_at is null
           limit 1""",
        (user_id,),
    ).fetchone()
    if not google_only:
        return False
    missing = conn.execute(
        """select 1 from policy_documents pd
           where pd.kind in ('terms', 'privacy') and pd.is_current
             and not exists (
                 select 1 from policy_acceptances pa
                 where pa.user_id=%s and pa.policy_id=pd.id
             )
           limit 1""",
        (user_id,),
    ).fetchone()
    return missing is not None


def accept_current_terms(conn, user_id: str, ip: str | None, context: str = 'signup') -> None:
    """Grava aceite idempotente das versões vigentes de termos e privacidade."""
    for kind in ('terms', 'privacy'):
        conn.execute(
            """insert into policy_acceptances(user_id, policy_id, context, ip)
               select %s, pd.id, %s, %s from policy_documents pd
               where pd.kind=%s and pd.is_current
                 and not exists (
                     select 1 from policy_acceptances pa
                     where pa.user_id=%s and pa.policy_id=pd.id
                 )""",
            (user_id, context, ip, kind, user_id),
        )
