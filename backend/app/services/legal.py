"""Documentos legais: renderização dinâmica de Parâmetros, validação do fornecedor e preservação histórica dos aceites."""
from hashlib import sha256
import json
import re
from psycopg.types.json import Jsonb
from ..core import timeutil
from ..core.db import all_, insert, one
from ..core.errors import AppError, conflict
from .owner_payouts import PAYOUT_DELAY
from .settings_store import get_settings

CONNECTION_POLICY_VERSION = 'MEL-0015-v1-minuta'
REVISED_CONNECTION_POLICY_VERSION = 'MEL-0015-v2'
UNRESOLVED_MARKERS = ('[PREENCHER', '[COMPLETAR', '[VALIDAR', 'MINUTA')
_PLACEHOLDER_RE = re.compile(r'\{[^\W\d]\w*\}')
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
_NOREPLY_RE = re.compile(r'^(?:nao[-_.]?responda|no[-_.]?reply|noreply)(?:\+.*)?@', re.I)
_LTDA_SUFFIX_RE = re.compile(r'[\s,]+ltda\.?$', re.I)
# Trecho "Fulano Ltda, inscrito no CPF <11 dígitos>" como foi congelado em aceites antigos.
_CPF_LABEL_RE = re.compile(r'(?:\s+ltda\.?)?,\s*inscrit[oa] no (?:CNPJ/)?CPF (?:\D{0,3}\d){11}(?!\d)', re.I)


def unresolved_markers(text: str | None) -> list[str]:
    """Identifica lacunas ou marcações de minuta que impedem publicação/ativação."""
    upper = str(text or '').upper()
    return [m for m in UNRESOLVED_MARKERS if m in upper]


def unknown_placeholders(st: dict, title: str | None, body: str | None) -> list[str]:
    """Card 669: {nomes} que o jogador veria entre chaves. O título nunca é renderizado."""
    known = variables_from_settings(st)
    found = _PLACEHOLDER_RE.findall(str(title or '')) + [
        p for p in _PLACEHOLDER_RE.findall(str(body or '')) if p not in known]
    return list(dict.fromkeys(found))


def is_connection_policy_version(version: str | None) -> bool:
    return str(version or '').strip().startswith('MEL-0015-')


def policy_activation_blockers(st: dict, doc: dict, *, require_connection_version: bool = False) -> list[str]:
    """Bloqueios objetivos para publicar ou ativar uma versão de documento jurídico."""
    reasons: list[str] = []
    if require_connection_version and not is_connection_policy_version(doc.get('version')):
        reasons.append('Use uma versão específica de requisitos de conexão (prefixo MEL-0015-).')
    if doc.get('requires_legal_review') is True:
        reasons.append('A versão ainda exige revisão jurídica (requires_legal_review=true).')
    markers = unresolved_markers(doc.get('title')) + unresolved_markers(doc.get('body'))
    if markers:
        uniq = ', '.join(dict.fromkeys(markers))
        reasons.append(f'O texto ainda contém lacunas ou marcação de minuta não resolvidas ({uniq}).')
    unknown = unknown_placeholders(st, doc.get('title'), doc.get('body'))
    if unknown:
        reasons.append(f"O texto contém campos sem substituição ({', '.join(unknown)}). Corrija o nome ou remova as chaves.")
    readiness = supplier_readiness(st)
    if not readiness['ready']:
        reasons.append('Dados obrigatórios do fornecedor incompletos nos Parâmetros: ' + ', '.join(readiness['missing']) + '.')
    return reasons


def document_kind(raw: str | None) -> str | None:
    """Identifica CPF (11 dígitos) ou CNPJ (14 dígitos), recusando sequências repetidas ou tamanhos inválidos."""
    digits = re.sub(r'\D', '', str(raw or '').strip())
    if not digits or len(set(digits)) == 1:
        return None
    if len(digits) == 11:
        return 'CPF'
    if len(digits) == 14:
        return 'CNPJ'
    return None


def redact_cpf(text: str) -> str:
    """Card 530: tira o CPF de um texto já renderizado, só na exibição (o registro do aceite não muda)."""
    return _CPF_LABEL_RE.sub('', text)


def is_noreply_email(email: str | None) -> bool:
    return bool(_NOREPLY_RE.match(str(email or '').strip()))


def validate_monitored_email(email: str | None) -> str | None:
    """Retorna mensagem de erro se o e-mail for inválido ou do tipo nao-responda@."""
    cleaned = str(email or '').strip()
    if not cleaned:
        return None
    if not _EMAIL_RE.match(cleaned) or len(cleaned) > 200:
        return 'Informe um e-mail válido.'
    if is_noreply_email(cleaned):
        return 'Use um e-mail efetivamente monitorado (não utilize nao-responda@ ou noreply@).'
    return None


def validate_company_document(raw: str | None) -> str | None:
    cleaned = str(raw or '').strip()
    if not cleaned:
        return None
    if len(cleaned) > 200 or document_kind(cleaned) is None:
        return 'Informe um CPF (11 dígitos) ou CNPJ (14 dígitos) válido.'
    return None


def supplier_readiness(st: dict) -> dict:
    """Verifica se os dados obrigatórios do fornecedor e canal monitorado estão preenchidos nos Parâmetros."""
    missing = []
    name = str(st.get('company_legal_name') or '').strip()
    if len(name) < 3 or name.lower() in ('timedefora', 'time de fora'):
        missing.append('company_legal_name')
    if document_kind(st.get('company_document')) is None:
        missing.append('company_document')
    if len(str(st.get('company_address') or '').strip()) < 5:
        missing.append('company_address')
    email = str(st.get('support_email') or '').strip()
    if not email or validate_monitored_email(email) is not None:
        missing.append('support_email')
    return {'ready': not missing, 'missing': missing}


def _connection_policy_version(st: dict) -> str:
    return str(st.get('checkout_connection_policy_version') or CONNECTION_POLICY_VERSION).strip() or CONNECTION_POLICY_VERSION


def checkout_connection_policy(conn):
    st = get_settings(conn)
    if st.get('checkout_connection_consent_enabled') is not True:
        return None
    target_version = _connection_policy_version(st)
    if not is_connection_policy_version(target_version):
        raise conflict('connection_policy_unavailable', 'Versão configurada de requisitos de conexão é inválida.')
    doc = one(conn, "select id, version, title, body, requires_legal_review from policy_documents where kind='cancellation' and version=%s",
              (target_version,))
    if not doc:
        raise conflict('connection_policy_unavailable', 'Consentimento indisponível. Contate o suporte.')
    # Defesa em profundidade: impede exibir versão nova ainda em revisão jurídica, com lacunas ou com fornecedor incompleto.
    if doc['version'] != CONNECTION_POLICY_VERSION:
        blockers = policy_activation_blockers(st, doc, require_connection_version=True)
        if blockers:
            raise conflict('connection_policy_unavailable', ' '.join(blockers))
    requirements = {key: st[key] for key in ('min_download_mbps', 'max_rtt_ms', 'max_jitter_ms')}
    body = render_from_settings(st, doc['body'])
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


CANCELLATION_ACCEPTED_SQL = """select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                        where a.user_id=%s and d.kind='cancellation' and d.is_current limit 1"""


def cancellation_accepted(conn, user_id: str) -> bool:
    """MEL-0126: a conta já aceitou a versão vigente (no cadastro ou numa reserva anterior)."""
    return one(conn, CANCELLATION_ACCEPTED_SQL, (user_id,)) is not None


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


def _ai_retention_days(conn) -> int:
    from .ai_config import DEFAULT_RETENTION_DAYS
    if conn is None or not hasattr(conn, 'execute'):
        return DEFAULT_RETENTION_DAYS
    try:
        row = conn.execute('select retention_days from ai_provider_config where id=1').fetchone()
        if row and row.get('retention_days'):
            return int(row['retention_days'])
    except Exception:
        pass
    return DEFAULT_RETENTION_DAYS


_WEEKDAYS = ('segunda-feira', 'terça-feira', 'quarta-feira', 'quinta-feira', 'sexta-feira', 'sábado', 'domingo')


def streamer_payout_rule(st: dict) -> str:
    """Card 597: prazo da comissão do streamer, igual no e-mail e nos termos e igual no Pix e no Stripe. As esperas
    são as do código (o parâmetro desde a aprovação do pagamento e `PAYOUT_DELAY` desde o fim da
    sessão); o dia e a hora do repasse semanal do Stripe vêm dos Parâmetros."""
    days = st.get('payout_delay_days', 7)
    hours = int(PAYOUT_DELAY.total_seconds() // 3600)
    unit = 'dia' if days == 1 else 'dias'
    return (f'Liberada {days} {unit} depois da aprovação do pagamento e somente depois de a sessão terminar '
            f'sem incidente (mínimo de {hours} horas após a sessão). Pelo Stripe, o envio é no repasse semanal de '
            f"{_WEEKDAYS[int(st.get('stripe_payout_weekday', 0))]}, {int(st.get('stripe_payout_hour', 10))}h, horário de Brasília.")


# Card 656: o valor retido não expira; o prazo não depende mais de parâmetro.
STREAMER_RETENTION_RULE = (
    'O valor retido por falta de cadastro não é perdido nem apropriado pela Plataforma: é crédito seu, reclamável '
    'mediante a regularização do cadastro por pelo menos 12 meses. Depois disso vale a prescrição legal, e o valor '
    'continua registrado no seu extrato enquanto for exigível.')


def variables_from_settings(st: dict, *, ai_retention_days: int = 5) -> dict[str, str]:
    share = int(st.get('owner_share_bps') or 0)
    doc = str(st.get('company_document') or '').strip()
    kind = document_kind(doc)
    address = str(st.get('company_address') or '').strip()
    retention = min(100, max(0, int(st.get('cancel_late_retention_pct') or 0)))   # mesmo limite de refund_policy
    minutes = int(PAYOUT_DELAY.total_seconds() // 60)
    support_email = str(st.get('support_email') or '').strip()
    privacy_email = str(st.get('privacy_email') or '').strip() or support_email
    dpo_contact = str(st.get('dpo_contact') or '').strip() or privacy_email
    support_fallback = 'o Suporte do site (timedefora.com.br/suporte)'
    # Card 530: documentos publicados só mostram CNPJ; CPF é dado pessoal e sem CNPJ não há "Ltda".
    name = str(st.get('company_legal_name') or 'timedefora').strip()
    if kind != 'CNPJ':
        name = _LTDA_SUFFIX_RE.sub('', name)
    return {
        '{empresa}': name,
        '{empresa_documento}': f', inscrita no CNPJ {doc}' if kind == 'CNPJ' else '',
        '{empresa_endereco}': (f', com endereço em {address}' if kind == 'CPF' else f', com sede em {address}') if address else '',
        '{canal_suporte}': 'Suporte do site (timedefora.com.br/suporte)',
        '{email_suporte}': support_email or support_fallback,
        '{email_privacidade}': privacy_email or support_fallback,
        '{encarregado_lgpd}': dpo_contact or support_fallback,
        '{prazo_streamer}': streamer_payout_rule(st),
        '{dia_repasse_stripe}': _WEEKDAYS[int(st.get('stripe_payout_weekday', 0))],
        '{hora_repasse_stripe}': str(int(st.get('stripe_payout_hour', 10))),
        '{prazo_repasse_novo}': (f"{st.get('payout_delay_days', 7)} {'dia' if st.get('payout_delay_days', 7) == 1 else 'dias'} após a aprovação do pagamento e somente depois de a sessão terminar sem incidente, com mínimo de 24 horas após a sessão"),
        '{retencao_streamer}': STREAMER_RETENTION_RULE,
        '{parcela_proprietario}': _pct(share),
        '{parcela_plataforma}': _pct(10000 - share),
        '{prazo_repasse}': f'{minutes // 60} horas' if minutes and minutes % 60 == 0 else f'{minutes} minutos',
        '{prazo_repasse_operacional}': str(st.get('owner_payout_sla_text') or 'em até 2 dias úteis após o encerramento da sessão, por transferência Pix manual da equipe').strip(),
        '{percentual_retido}': _pct(retention * 100),
        '{percentual_devolvido_atraso}': _pct((100 - retention) * 100),
        '{antecedencia_reembolso}': str(st.get('cancel_full_refund_min_minutes_before')),
        '{tempo_pagamento}': str(st.get('hold_minutes')),
        '{min_download_mbps}': str(st.get('min_download_mbps')),
        '{max_rtt_ms}': str(st.get('max_rtt_ms')),
        '{max_jitter_ms}': str(st.get('max_jitter_ms')),
        '{retencao_ia_dias}': str(ai_retention_days),
        '{retencao_anexos_dias}': str(st.get('support_attachment_retention_days', 5)),
    }


def variables(conn) -> dict[str, str]:
    st = get_settings(conn)
    return variables_from_settings(st, ai_retention_days=_ai_retention_days(conn))


def render_from_settings(st: dict, text: str, *, ai_retention_days: int = 5) -> str:
    for key, value in variables_from_settings(st, ai_retention_days=ai_retention_days).items():
        text = text.replace(key, value)
    return text.strip()


def render(conn, text: str) -> str:
    for key, value in variables(conn).items():
        text = text.replace(key, value)
    return text.strip()


def document_hash(doc_id, version: str, title: str, body: str) -> str:
    payload = json.dumps([str(doc_id), version, title or '', body], ensure_ascii=False)
    return sha256(payload.encode('utf-8')).hexdigest()


def snapshot_details(conn, doc: dict, *, accepted_at=None, extra: dict | None = None) -> dict:
    """Congela o texto renderizado e o hash do documento no momento do aceite."""
    body = render(conn, doc['body'])
    now = accepted_at or timeutil.now()
    return {
        'title': doc['title'],
        'version': doc['version'],
        'body': body,
        'text_hash': document_hash(doc['id'], doc['version'], doc.get('title', ''), body),
        'accepted_at': now.isoformat(),
        **(extra or {}),
    }


def record_acceptance(conn, user_id, doc: dict, context: str, ip: str | None,
                      *, reservation_id=None, extra: dict | None = None) -> dict:
    """Registra aceite preservando o texto efetivamente exibido e seu hash (imutável após mudança de parâmetros)."""
    details = snapshot_details(conn, doc, extra=extra)
    return insert(conn, 'policy_acceptances', {
        'user_id': user_id,
        'policy_id': doc['id'],
        'context': context,
        'reservation_id': reservation_id,
        'ip': ip,
        'details': Jsonb(details),
    })


def sections(body: str) -> list[str]:
    """Títulos das cláusulas ("## ...") — no termo do proprietário, cada uma exige aceite."""
    return [line[3:].strip() for line in body.splitlines() if line.startswith('## ')]


def has_column(conn, table: str, column: str) -> bool:
    """Compatibilidade durante deploy: verifica coluna opcional da migração 113 sem erro 500."""
    if conn is None or not hasattr(conn, 'execute'):
        return True
    row = conn.execute(
        """select 1 from information_schema.columns
           where table_schema='public' and table_name=%s and column_name=%s limit 1""",
        (table, column),
    ).fetchone()
    return row is not None


def adult_confirmed(conn, user_id: str) -> bool:
    """True se o titular declarou ter 18 anos ou mais (ou se a coluna da migração 113 ainda não foi aplicada)."""
    row = conn.execute(
        """select to_jsonb(u) ? 'adult_confirmed_at' as has_col,
                  to_jsonb(u)->>'adult_confirmed_at' as adult_confirmed_at
           from users u where u.id=%s and u.deleted_at is null""",
        (user_id,),
    ).fetchone()
    if not row:
        return False
    if not row.get('has_col', True):
        return True
    return row.get('adult_confirmed_at') is not None


def terms_pending(conn, user_id: str) -> bool:
    """True se a conta não excluída não aceitou as versões vigentes de termos/privacidade ou não declarou ter 18+.
    Card 655: vale para contas com senha e Google. Quem é da equipe só é cobrado ao reservar (o site não redireciona)."""
    user = conn.execute(
        """select to_jsonb(u) ? 'adult_confirmed_at' as has_adult_col,
                  to_jsonb(u)->>'adult_confirmed_at' as adult_confirmed_at
           from users u where u.id=%s and u.deleted_at is null""",
        (user_id,),
    ).fetchone()
    if not user:
        return False
    if user.get('has_adult_col', True) and user.get('adult_confirmed_at') is None:
        return True
    missing = conn.execute(
        """select 1 from policy_documents pd
           where pd.kind in ('terms', 'privacy') and pd.is_current
             and not exists (
                 select 1 from policy_acceptances pa
                 join policy_documents accepted on accepted.id=pa.policy_id
                 where pa.user_id=%s and (accepted.id=pd.id
                       -- Card 601: versão que não pede novo aceite (to_jsonb: antes da migração 146, exige).
                       -- Vale o aceite dado desde a última versão que pedia aceite novo (nunca um anterior a ela).
                       or (accepted.kind=pd.kind and to_jsonb(pd)->>'requires_reacceptance'='false'
                           and accepted.published_at >= coalesce((select max(r.published_at) from policy_documents r
                                   where r.kind=pd.kind and r.published_at<=pd.published_at
                                     and coalesce(to_jsonb(r)->>'requires_reacceptance', 'true')='true'),
                               accepted.published_at)))
             )
           limit 1""",
        (user_id,),
    ).fetchone()
    return missing is not None


def require_accepted(conn, user_id: str) -> None:
    """Card 655: recusa o uso de recurso do sistema enquanto a versão vigente não for aceita."""
    if terms_pending(conn, user_id):
        raise AppError(403, 'terms_required', 'Aceite os Termos de Uso e a Política de Privacidade para continuar.')


def shown_documents_outdated(conn, shown: dict[str, str]) -> bool:
    """True se algum documento vigente difere do que a tela mostrou (versão ou texto renderizado)."""
    for kind in ('terms', 'privacy', 'cancellation'):
        doc = one(conn, 'select id, version, title, body from policy_documents where kind=%s and is_current', (kind,))
        if doc and shown.get(kind) != document_hash(doc['id'], doc['version'], doc['title'], render(conn, doc['body'])):
            return True
    return False


def accept_current_terms(conn, user_id: str, ip: str | None, context: str = 'signup',
                         *, extra: dict | None = None) -> None:
    """Grava aceite idempotente das versões vigentes de termos, privacidade e cancelamento, congelando texto e hash."""
    for kind in ('terms', 'privacy', 'cancellation'):
        doc = one(conn, 'select id, version, title, body from policy_documents where kind=%s and is_current', (kind,))
        if not doc:
            continue
        exists = one(conn, 'select 1 from policy_acceptances where user_id=%s and policy_id=%s limit 1',
                     (user_id, doc['id']))
        if not exists:
            record_acceptance(conn, user_id, doc, context, ip, extra=extra)


def archive_current(conn, kind: str, body: str | None = None) -> None:
    """Card 655: guarda o texto da versão que acabou de entrar em vigor, como é exibido (migração 152)."""
    if not has_column(conn, 'policy_documents', 'archived_body'):
        return
    doc = one(conn, 'select id, body from policy_documents where kind=%s and is_current and archived_body is null', (kind,))
    if doc:
        conn.execute('update policy_documents set archived_body=%s where id=%s',
                     (body if body is not None else render(conn, doc['body']), doc['id']))


def pending_changes(conn, user_id: str) -> tuple[bool, list[str]]:
    """Card 655: quem já tinha aceitado uma versão anterior vê o que mudou nas que faltam aceitar."""
    accepted_before = one(conn, """select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                                   where a.user_id=%s and d.kind in ('terms','privacy') limit 1""", (user_id,))
    if not accepted_before:
        return False, []
    rows = all_(conn, """select d.kind, to_jsonb(d)->>'change_summary' summary from policy_documents d
                         where d.is_current and d.kind in ('terms','privacy','cancellation')
                           and not exists (select 1 from policy_acceptances a where a.user_id=%s and a.policy_id=d.id)
                         order by array_position(array['terms','cancellation','privacy'], d.kind)""", (user_id,))
    if not any(row['kind'] != 'cancellation' for row in rows):   # falta só a maioridade: nada mudou
        return False, []
    lines = [line.strip().lstrip('-•').strip() for row in rows for line in (row['summary'] or '').splitlines()]
    return True, [line for line in lines if line]
