"""Card 604: vigência agendada dos Termos do Streamer.

Publicar uma versão a deixa agendada (`scheduled_for`): a anterior continua vigente, e é a única que se aceita, até
a data. Na data a agendada vira `is_current` (`promote`), e só então o novo aceite passa a ser exigido. Vigência
imediata é exceção do superadministrador, com motivo."""
from __future__ import annotations

from datetime import timedelta

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from . import legal, notifications
from .settings_store import get_settings

KIND = 'streamer_terms'
EVENT = 'streamer_terms'
DAYS_KEY = 'streamer_terms_notice_days'
RETENTION_KEY = 'streamer_retained_expiry_days'
LOCK_ID = 604001        # serializa publicar, reagendar e entrar em vigor
MIN_NOTICE_DAYS = 30    # card 652: prazo prometido na cláusula 10 dos termos
LINKED = "streamers s join users u on u.id=s.user_id and u.status<>'deleted'"


def notice_days(conn) -> int:
    """Valor gravado antes do card 652 pode estar abaixo do mínimo: o prometido prevalece."""
    return max(MIN_NOTICE_DAYS, int(get_settings(conn)[DAYS_KEY]))


def lock(conn) -> None:
    conn.execute('select pg_advisory_xact_lock(%s)', (LOCK_ID,))


def lock_shared(conn) -> None:
    """Para quem vincula uma conta: espera a publicação em curso (e ela espera o vínculo). Pedir antes de qualquer
    trava de linha e depois de `promote`."""
    conn.execute('select pg_advisory_xact_lock_shared(%s)', (LOCK_ID,))


def pending(conn) -> dict | None:
    return one(conn, 'select * from policy_documents where kind=%s and scheduled_for is not null', (KIND,))


def _stale(conn) -> dict | None:
    """Agendada que precisa mudar de estado: a data chegou, ou a vigente já não é a que ela ia substituir."""
    return one(conn, """select d.*, d.replaces_id is distinct from
            (select id from policy_documents where kind=d.kind and is_current) overtaken
        from policy_documents d where d.kind=%s and d.scheduled_for is not null
          and (d.scheduled_for <= %s or d.replaces_id is distinct from
               (select id from policy_documents where kind=d.kind and is_current))""", (KIND, timeutil.now()))


def promote(conn) -> str | None:
    """Põe em vigor a versão cuja data chegou. Se outra versão foi publicada por fora depois do agendamento (ex.:
    migração), ela prevalece e a agendada é descartada. Sem nada a fazer, é só uma consulta."""
    if not _stale(conn):
        return None
    lock(conn)
    from . import payout_deadline
    payout_deadline.lock(conn, exclusive=True)
    doc = _stale(conn)      # outro pode ter feito enquanto esperava a trava
    if not doc:
        return None
    # Ato do sistema: a auditoria não leva o autor nem o IP de quem só fez a leitura que disparou a virada.
    actor = one(conn, """select current_setting('app.actor_id', true) id, current_setting('app.actor_ip', true) ip""")
    _set_actor(conn, '', '')
    if doc['overtaken']:
        conn.execute('update policy_documents set scheduled_for=null, superseded_at=%s where id=%s',
                     (timeutil.now(), doc['id']))
        audit_event(conn, 'streamer.terms_discarded', 'policy_documents', doc['id'],
                    details={'version': doc['version']})
    else:
        conn.execute('update policy_documents set is_current=false where kind=%s and is_current', (KIND,))
        conn.execute("""update policy_documents set is_current=true, published_at=scheduled_for, scheduled_for=null,
                        frozen_retention_days=null where id=%s""", (doc['id'],))
        audit_event(conn, 'streamer.terms_effective', 'policy_documents', doc['id'],
                    details={'version': doc['version']})
    _set_actor(conn, actor['id'] or '', actor['ip'] or '')
    if not doc['overtaken'] and payout_deadline.is_streamer_payout_terms(doc['body']):
        payout_deadline.notify_terms_rollout(conn)
    return None if doc['overtaken'] else doc['version']


def _set_actor(conn, actor_id: str, ip: str) -> None:
    conn.execute("select set_config('app.actor_id', %s, true), set_config('app.actor_ip', %s, true)", (actor_id, ip))


def promote_due() -> int:
    """Worker."""
    with tx() as conn:
        return 1 if promote(conn) else 0


def _message(doc: dict, change: str) -> str:
    if not doc['scheduled_for']:
        return (f"Os Termos do Streamer mudaram (versão {doc['version']}) e já estão valendo.{change} "
                'Leia e aceite a nova versão na página do streamer.')
    return (f"Há uma nova versão dos Termos do Streamer ({doc['version']}), que passa a valer em "
            f"{timeutil.fmt(doc['scheduled_for'])}.{change} Até lá continua valendo a versão atual. A partir dessa "
            'data será preciso ler e aceitar a nova versão na página do streamer.')


def _notify(conn, doc: dict, user_id, change: str = '') -> None:
    conn.execute('''insert into streamer_terms_notices(policy_id, user_id, notified_at) values (%s,%s,%s)
                    on conflict (policy_id, user_id) do nothing''',
                 (doc['id'], user_id, timeutil.now()))
    scheduled = doc['scheduled_for']
    variables = {'aviso': _message(doc, change), 'versao': doc['version'], 'mudanca': change,
                 'data_vigencia': timeutil.fmt(scheduled or doc['published_at'])}
    notifications.notify(conn, str(user_id), EVENT, variables,
                         template=f"{EVENT}_{'scheduled' if scheduled else 'now'}",
                         dedupe=f"{EVENT}:{doc['id']}:{doc['announced_at'].isoformat()}:{bool(doc['scheduled_for'])}:{user_id}", link='/streamer')


def notify_newly_linked(conn, user_id) -> None:
    """Quem se vincula durante o prazo também recebe o aviso com a data."""
    doc = pending(conn)
    if doc:
        _notify(conn, doc, user_id)


def publish(conn, policy_id, by_user, *, immediate: bool = False, reason: str = '', change: str = '') -> dict:
    """Agenda (ou põe em vigor já) um documento ainda não vigente e avisa os vinculados. Substitui o que estava
    agendado: só existe uma versão futura, e o prazo de aviso conta de novo."""
    lock(conn)
    promote(conn)
    from . import payout_deadline
    payout_deadline.lock(conn, exclusive=True)
    candidate = one(conn, 'select version, body from policy_documents where id=%s', (policy_id,))
    frozen = payout_deadline.freeze_policy_body(conn, KIND, candidate['version'], candidate['body'])
    conn.execute('update policy_documents set body=%s where id=%s', (frozen, policy_id))
    conn.execute("select set_config('app.actor_id', %s, true)", (str(by_user),))     # autor na auditoria
    now = timeutil.now()
    replaced = one(conn, '''update policy_documents set scheduled_for=null, superseded_at=%s
        where kind=%s and id<>%s and scheduled_for is not null returning version, scheduled_for''',
                   (now, KIND, policy_id))
    if replaced:
        previous = one(conn, 'select announced_at from policy_documents where kind=%s and version=%s',
                       (KIND, replaced['version']))
        change += (f" Ela substitui a versão {replaced['version']}, anunciada em "
                   f"{timeutil.fmt(previous['announced_at'])}, que não vai mais valer; o prazo de aviso recomeça.")
    if immediate:
        conn.execute('update policy_documents set is_current=false where kind=%s and is_current', (KIND,))
        # Antecipar uma agendada não apaga a data do primeiro aviso.
        doc = one(conn, '''update policy_documents set is_current=true, published_at=%s,
            announced_at=case when scheduled_for is null then %s else announced_at end,
            scheduled_for=null, immediate_reason=%s, frozen_retention_days=null where id=%s returning *''',
                  (now, now, reason, policy_id))
    else:
        days = notice_days(conn)
        # `published_at` preenchido desde o anúncio: a versão anunciada não pode mais ser editada.
        doc = one(conn, """update policy_documents set published_at=%s, announced_at=%s, scheduled_for=%s,
            immediate_reason=null, frozen_retention_days=null,
            replaces_id=(select id from policy_documents where kind=%s and is_current)
            where id=%s returning *""", (now, now, now + timedelta(days=days), KIND, policy_id))
    audit_event(conn, 'streamer.terms_published_now' if immediate else 'streamer.terms_scheduled',
                'policy_documents', policy_id, reason=reason or None,
                details={'version': doc['version'],
                         'effective_at': (doc['scheduled_for'] or doc['published_at']).isoformat()})
    for row in all_(conn, f'select distinct s.user_id from {LINKED}'):
        _notify(conn, doc, row['user_id'], change)
    if immediate and payout_deadline.is_streamer_payout_terms(doc['body']):
        payout_deadline.notify_terms_rollout(conn)
    return doc


def effective_retention_days(conn, doc: dict | None = None) -> int:
    """Prazo da comissão retida escrito na versão vigente: o anterior enquanto a mudança não entra em vigor."""
    doc = doc or one(conn, 'select frozen_retention_days from policy_documents where kind=%s and is_current', (KIND,))
    frozen = doc and doc.get('frozen_retention_days')
    return int(get_settings(conn).get(RETENTION_KEY) or 0) if frozen is None else frozen


def render(conn, doc: dict) -> str:
    body = doc['body']
    if doc.get('frozen_retention_days') is not None:
        body = body.replace('{retencao_streamer}',
                            legal.streamer_retention_rule({RETENTION_KEY: doc['frozen_retention_days']}))
    from . import payout_deadline
    if not payout_deadline.is_streamer_payout_terms(body):
        st = {**get_settings(conn), 'payout_delay_days': 7}
        return legal.render_from_settings(st, body, ai_retention_days=legal._ai_retention_days(conn))
    return legal.render(conn, body)


def upcoming(conn) -> dict | None:
    """Para o portal: a versão agendada, só para leitura (não se aceita antes da data)."""
    doc = pending(conn)
    if not doc:
        return None
    return {'version': doc['version'], 'title': doc['title'], 'body': render(conn, doc),
            'effective_at': doc['scheduled_for']}


def overview(conn) -> dict:
    """Tela do superadministrador: vigente, agendada e quem foi avisado dela."""
    promote(conn)
    current = one(conn, 'select id, version, published_at from policy_documents where kind=%s and is_current', (KIND,))
    doc = pending(conn)
    # `linked` separa quem foi desvinculado ou excluiu a conta depois do aviso.
    notified = [] if not doc else all_(conn, f'''select u.username, u.full_name, n.notified_at,
            exists (select 1 from {LINKED} where s.user_id=n.user_id) linked
        from streamer_terms_notices n join users u on u.id=n.user_id where n.policy_id=%s
        order by n.notified_at, u.username''', (doc['id'],))
    linked = one(conn, f'select count(distinct s.user_id) n from {LINKED}')['n']
    return {'current': current, 'notice_days': notice_days(conn), 'linked': linked,
            'scheduled': doc and {k: doc[k] for k in ('id', 'version', 'title', 'announced_at', 'scheduled_for')},
            'notified': notified}
