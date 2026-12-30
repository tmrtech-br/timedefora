"""Prazo compartilhado dos repasses, contado desde a aprovação."""
from datetime import timedelta
import re

from .settings_store import get_settings, without_settings_snapshot


def delay(conn):
    with without_settings_snapshot():
        value = get_settings(conn)['payout_delay_days']
    if type(value) is not int or not 1 <= value <= 30:
        raise ValueError('Prazo de repasse inválido')
    return timedelta(days=value)


def lock(conn, *, exclusive=False):
    """Serializa alteração do prazo com decisões transacionais de repasse."""
    function = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
    conn.execute(f'select {function}(%s)', (598071,))


def _numeric_version_at_least(value, minimum):
    match = re.fullmatch(r'(\d+)\.(\d+)(?:\.\d+)*', str(value or ''))
    return bool(match and tuple(map(int, match.groups())) >= minimum)


STREAMER_PAYOUT_CLAUSE = 'Este prazo se aplica a novas vendas após o aceite deste termo.'


def is_streamer_payout_terms(body):
    return STREAMER_PAYOUT_CLAUSE in str(body or '')


def _accepted_days(body, *, owner):
    """Extrai o prazo do texto efetivamente aceito, nunca do parâmetro atual."""
    pattern = r'(?<!\d)(\d{1,2})\s+dias?\s+(?:após a|depois da)\s+aprovação do pagamento'
    matches = [int(n) for n in re.findall(pattern, str(body or ''), flags=re.IGNORECASE)]
    return matches[0] if len(matches) == 1 and 1 <= matches[0] <= 30 else None


def sale_snapshot(conn, owner_user_id, streamer_user_id):
    """Congela o prazo do texto aceito; NULL preserva a regra anterior do respectivo meio."""
    from . import owner_terms
    from ..core.errors import conflict
    lock(conn)
    owner_policy = owner_terms.document(conn) if owner_user_id else None
    owner_days = None
    if owner_policy and owner_terms.is_payout_terms(owner_policy['version']):
        accepted = conn.execute("""select details->>'body' as body from policy_acceptances
            where user_id=%s and policy_id=%s and context='owner_enrollment'""",
            (owner_user_id, owner_policy['id'])).fetchone()
        if accepted:
            owner_days = _accepted_days(accepted['body'], owner=True)
            if owner_days is None:
                raise conflict('payout_terms_invalid', 'O prazo aceito pelo proprietário precisa ser revisado antes da venda.')
    streamer_days = None
    if streamer_user_id:
        accepted = conn.execute("""select d.version, d.body as policy_body, a.details->>'body' as body from policy_acceptances a
            join policy_documents d on d.id=a.policy_id
            where a.user_id=%s and a.context='streamer_enrollment' and d.kind='streamer_terms'
              and d.is_current for share of d""", (streamer_user_id,)).fetchone()
        if accepted and is_streamer_payout_terms(accepted['policy_body']) and is_streamer_payout_terms(accepted['body']):
            streamer_days = _accepted_days(accepted['body'], owner=False)
            if streamer_days is None:
                raise conflict('payout_terms_invalid', 'O prazo aceito pelo streamer precisa ser revisado antes da venda.')
    return {'owner_payout_days': owner_days, 'streamer_payout_days': streamer_days}


def freeze_policy_body(conn, kind, version, body):
    """Fixa o texto de prazo na publicação para que não mude sob aceites já registrados."""
    from . import legal, owner_terms
    if kind == 'owner_terms' and owner_terms.is_payout_terms(version):
        marker = '{prazo_repasse_novo}'
        value = legal.variables_from_settings(get_settings(conn))[marker]
    elif kind == 'streamer_terms' and is_streamer_payout_terms(body):
        marker = '{prazo_streamer}'
        st = get_settings(conn)
        value = legal.streamer_payout_rule(st)
        current_slot = (f"{legal._WEEKDAYS[int(st.get('stripe_payout_weekday', 0))]}, "
                        f"{int(st.get('stripe_payout_hour', 10))}h, horário de Brasília.")
        value = value.replace(current_slot, '{dia_repasse_stripe}, {hora_repasse_stripe}h, horário de Brasília.')
    else:
        return body
    frozen = body.replace(marker, value)
    if _accepted_days(frozen, owner=kind == 'owner_terms') is None:
        from ..core.errors import conflict
        raise conflict('payout_terms_invalid', 'Revise o prazo no termo antes de publicar.')
    return frozen


def prepare_revised_terms(conn):
    """Cria candidatas para revisão, sem publicar nem presumir início de vigência."""
    from ..core.db import all_, insert, one
    from ..core.errors import conflict
    from . import owner_terms
    for kind, minimum in (('owner_terms', (2, 4)), ('streamer_terms', (1, 3))):
        doc = one(conn, 'select * from policy_documents where kind=%s and is_current for update', (kind,))
        if not doc or not _numeric_version_at_least(doc['version'], minimum) or (kind == 'streamer_terms' and not is_streamer_payout_terms(doc['body'])):
            continue  # as candidatas iniciais já existem e ainda não estão vigentes
        if kind == 'owner_terms':
            pattern = r'\b\d{1,2} dias? após a aprovação do pagamento e somente depois de a sessão terminar sem incidente, com mínimo de 24 horas após a sessão'
            marker = '{prazo_repasse_novo}'
        else:
            pattern = r'Liberada \d{1,2} dias? depois da aprovação do pagamento e somente depois de a sessão terminar sem incidente \(mínimo de 24 horas após a sessão\)\. Pelo Stripe, o envio é no repasse semanal de [^.]+\.'
            marker = '{prazo_streamer}'
        candidate_body, count = re.subn(pattern, marker, doc['body'], count=1)
        if count != 1:
            raise conflict('payout_terms_review_required', 'Não foi possível preparar o termo de repasse; revise a cláusula antes de alterar o prazo.')
        versions = {r['version'] for r in all_(conn, 'select version from policy_documents where kind=%s', (kind,))}
        major, minor = map(int, doc['version'].split('.')[:2])
        while f'{major}.{minor + 1}' in versions:
            minor += 1
        insert(conn, 'policy_documents', {'kind': kind, 'version': f'{major}.{minor + 1}',
               'title': doc['title'], 'body': candidate_body, 'is_current': False,
               'requires_legal_review': True, 'published_at': None})


def _notify_recipients(conn, *, message, dedupe):
    from ..core.db import all_
    from . import notifications
    owners = all_(conn, """select distinct ra.user_id from role_assignments ra
        join roles r on r.id=ra.role_id where r.code='owner' and ra.revoked_at is null""")
    streamers = all_(conn, "select distinct user_id from streamers where user_id is not null")
    for role, rows, link in (('owner', owners, '/proprietario/termos'),
                             ('streamer', streamers, '/streamer')):
        for row in rows:
            uid = str(row['user_id'])
            notifications.notify(conn, uid, 'payout_delay_changed', {'aviso': message},
                                 dedupe=f'{dedupe}:{role}:{uid}', link=link)


def notify_change(conn, previous, days, change_id):
    """Uma alteração vale somente para vendas futuras com o termo correspondente aceito."""
    _notify_recipients(conn, message=(
        f'O prazo proposto foi alterado de {previous} para {days} {'dia' if days == 1 else 'dias'}. '
        'A aplicação a novas vendas depende da publicação e do aceite do termo correspondente; '
        'vendas anteriores mantêm o prazo registrado.'), dedupe=f'payout_delay_changed:{change_id}')


def notify_terms_rollout(conn):
    """Avisa uma vez após publicação explícita das duas minutas revisadas."""
    from ..core.db import all_, one
    from psycopg.types.json import Jsonb
    lock(conn, exclusive=True)
    rows = all_(conn, """select kind, version, body from policy_documents
        where is_current and not requires_legal_review and kind in ('owner_terms','streamer_terms')""")
    docs = {row['kind']: row for row in rows}
    if not (_numeric_version_at_least(docs.get('owner_terms', {}).get('version'), (2, 4)) and
            is_streamer_payout_terms(docs.get('streamer_terms', {}).get('body'))):
        return
    marker = one(conn, """insert into global_settings(key,value) values ('card598_rollout_notified',%s)
        on conflict (key) do nothing returning key""", (Jsonb(True),))
    if marker:
        _notify_recipients(conn, message=(
            'Os termos de repasse foram atualizados. O prazo indicado em cada termo vale somente para '
            'vendas posteriores ao aceite; as anteriores mantêm o prazo anterior. '
            'A sessão deve terminar sem incidente há pelo menos 24 horas.'), dedupe='card598:rollout')
