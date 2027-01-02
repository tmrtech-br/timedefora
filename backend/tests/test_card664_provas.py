"""Card 664: fatos usados pelas regras ficam em tabelas próprias e não dependem do prazo da auditoria."""
from pathlib import Path

import psycopg
import pytest

from app.core.db import all_, audit_event, get_pool, one, tx
from app.services import stripe_statement
from app.services.stripe_provider import StripeProvider

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card511_excluir_console_solta_vinculo import _cenario, _desativar
from test_card511_reativar_conta import _desativar_pelo_dono, _marcada_pela_equipe, _status
from test_card597_streamer_s0 import _commission_sale, _delete
from test_card657_refund_policy import _age_payment, _quote

MIGRATION = Path(__file__).resolve().parents[1] / 'migrations/156_card664_provas_proprias.sql'


def _purge_audit():
    """Envelhece toda a auditoria além do maior prazo e roda a limpeza até não sobrar vencido."""
    with get_pool().connection() as c:
        c.execute('alter table audit_logs disable trigger audit_logs_no_update')
        c.execute("update audit_logs set occurred_at = occurred_at - interval '200 days'")
        c.execute('alter table audit_logs enable trigger audit_logs_no_update')
        had_index = c.execute("select to_regclass('public.audit_logs_retention_idx') as i").fetchone()['i']
        c.execute("""create index if not exists audit_logs_retention_idx on public.audit_logs
            (public.audit_retention_days(table_name, action, changed_fields), occurred_at, id)""")
        try:
            c.execute('update audit_retention_config set enabled=true')
            while c.execute('select audit_retention_batch() as n').fetchone()['n']:
                pass
        finally:
            c.execute('update audit_retention_config set enabled=false')
            if not had_index:
                c.execute('drop index if exists public.audit_logs_retention_idx')


def _count(sql, *args):
    with tx() as conn:
        return one(conn, sql, args)['n']


def _backfill_sql():
    return MIGRATION.read_text(encoding='utf-8').split('-- backfill:begin')[1].split('-- backfill:end')[0]


def _old_disabled_by(aid):
    """Consulta anterior, sobre a auditoria."""
    with tx() as conn:
        return one(conn, """select details->>'by' by from audit_logs
            where action='psn.account_disable_requested' and table_name='psn_accounts' and record_id=%s
            order by occurred_at desc, id desc limit 1""", (str(aid),))['by']


def _old_activated_at(user_id):
    with tx() as conn:
        return one(conn, """select max(occurred_at) as at from audit_logs
            where table_name='stripe_accounts' and record_id=%s and action='payment.stripe_status_changed'
              and details->>'to'='active'""", (str(user_id),))['at']


def _disable_events(aid):
    return _count("select count(*) n from audit_logs where action='psn.account_disable_requested' and record_id=%s",
                  str(aid))


def test_dono_continua_podendo_reativar_depois_da_limpeza(world):
    api, _, aid, _, _ = _cenario()
    _desativar_pelo_dono(aid)
    assert _old_disabled_by(aid) == 'owner'
    _purge_audit()
    assert _disable_events(aid) == 0
    assert _marcada_pela_equipe(api, aid) is False
    r = api.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 200, r.text
    assert _status(aid) == 'pending'


def test_ultimo_pedido_de_desativacao_vence_depois_da_limpeza(world):
    api, _, aid, _, _ = _cenario()
    _desativar_pelo_dono(aid)
    _desativar(aid)
    assert _old_disabled_by(aid) == 'team'
    _purge_audit()
    assert _marcada_pela_equipe(api, aid) is True
    assert api.post(f'/owner/psn-accounts/{aid}/reactivate').status_code == 409


@pytest.mark.parametrize('new_hour,new_minute', [(5, 30), (9, 0)], ids=['antecipada', 'adiada'])
def test_devolucao_de_fila_nao_muda_depois_da_limpeza(world, freeze, new_hour, new_minute):
    freeze(at(2, 5))
    api = login(make_user('fila664'))
    r = reserve(api, world, 30)
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    _age_payment(rid, 8)
    with tx() as conn:
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (at(2, new_hour, new_minute), at(2, 10), at(2, 10), rid))
    before = _quote(api, rid)
    assert before['band'] == 'early'
    _purge_audit()
    assert _count("select count(*) n from audit_logs where table_name='reservations' and record_id=%s", rid) == 0
    assert _quote(api, rid) == before


def test_cadastro_solto_continua_travado_depois_da_limpeza(world, freeze):
    person, admin, streamer, _ = _commission_sale(world, freeze, real=False)
    assert _delete(login(person), person).status_code == 202
    assert _count("select count(*) n from audit_logs where action='streamer.account_released' and record_id=%s",
                  str(streamer['id']))                                  # o que a consulta anterior lia
    _purge_audit()
    assert _count("select count(*) n from audit_logs where action='streamer.account_released'") == 0
    other = make_user('outra664')
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': other['email']})
    assert r.status_code == 409 and r.json()['code'] == 'recipient_has_history', r.text


def test_data_de_ativacao_do_stripe_permanece_depois_da_limpeza(world, monkeypatch):
    user = make_user('ativacao664', roles=('client', 'owner'))
    monkeypatch.setattr(stripe_statement.stripe_accounts, '_require', lambda conn, user_id: None)

    def offline(self, *args, **kwargs):
        from app.core.errors import AppError
        raise AppError(502, 'stripe_unavailable', 'fora do ar')

    monkeypatch.setattr(StripeProvider, 'request_v2', offline)
    monkeypatch.setattr(StripeProvider, 'request', offline)
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_664','active')",
                     (user['id'],))
        audit_event(conn, 'payment.stripe_status_changed', 'stripe_accounts', user['id'],
                    details={'from': 'pending', 'to': 'active'})
    old = _old_activated_at(user['id'])
    before = stripe_statement.account_details(user['id'])['activated_at']
    assert before == old.isoformat()
    _purge_audit()
    assert stripe_statement.account_details(user['id'])['activated_at'] == before


def test_preenchimento_inicial_e_igual_a_consulta_antiga_e_idempotente(world, freeze):
    api, _, aid, _, _ = _cenario()
    _desativar(aid)
    _desativar_pelo_dono_apos_reabrir(aid)
    freeze(at(2, 5))
    buyer = login(make_user('historico664'))
    rid = reserve(buyer, world, 30).json()['id']
    assert pay(buyer, rid).status_code == 200
    with tx() as conn:
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (at(2, 7), at(2, 7, 30), at(2, 7, 30), rid))
    admin, _ = admin_api('chefe664')
    streamer = admin.post('/admin/streamers', json={'name': 'Historico', 'platforms': ['twitch'], 'commission_bps': 1000})
    assert streamer.status_code == 201, streamer.text
    sid = streamer.json()['id']
    user = make_user('stripe664')
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, status) values (%s,'active')", (user['id'],))
        audit_event(conn, 'streamer.account_released', 'streamers', sid)
        audit_event(conn, 'payment.stripe_status_changed', 'stripe_accounts', user['id'], details={'to': 'active'})

    def snapshot():
        with tx() as conn:
            return {
                'psn': all_(conn, 'select psn_account_id::text id, disabled_by from psn_account_disable_proofs order by 1'),
                'res': all_(conn, 'select reservation_id::text id, confirmed_starts_at from reservation_purchase_facts order by 1'),
                'str': all_(conn, 'select streamer_id::text id, released_at from streamer_release_proofs order by 1'),
                'stripe': all_(conn, 'select user_id::text id, activated_at from stripe_accounts order by 1'),
            }

    recorded = snapshot()
    assert recorded['psn'] == [{'id': str(aid), 'disabled_by': 'owner'}]
    assert [r['confirmed_starts_at'] for r in recorded['res'] if r['id'] == rid] != [at(2, 7)]
    backfill = _backfill_sql()
    with get_pool().connection() as c, c.transaction():
        c.execute('truncate psn_account_disable_proofs, reservation_purchase_facts, streamer_release_proofs')
        c.execute('update stripe_accounts set activated_at=null')
        c.execute(backfill)
        c.execute(backfill)
    assert snapshot() == recorded
    with tx() as conn:
        old = one(conn, """select (new_data->>'starts_at')::timestamptz starts_at from audit_logs
            where table_name='reservations' and record_id=%s and new_data->>'status'='confirmed'
            order by id limit 1""", (rid,))
    assert [r['confirmed_starts_at'] for r in recorded['res'] if r['id'] == rid] == [old['starts_at']]


def test_repetir_preenchimento_atualiza_registro_mais_antigo_que_a_auditoria(world):
    """Reversão: eventos gravados com o gatilho removido entram ao repetir o preenchimento."""
    api, _, aid, _, _ = _cenario()
    _desativar_pelo_dono(aid)
    user = make_user('reverso664')
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, status) values (%s,'active')", (user['id'],))
        audit_event(conn, 'payment.stripe_status_changed', 'stripe_accounts', user['id'], details={'to': 'active'})
    with get_pool().connection() as c, c.transaction():
        c.execute('alter table audit_logs disable trigger card664_record_event')
        c.execute("""insert into audit_logs(source,action,table_name,record_id,occurred_at,details) values
            ('app','psn.account_disable_requested','psn_accounts',%s,now() + interval '1 hour','{"by":"team"}'),
            ('app','payment.stripe_status_changed','stripe_accounts',%s,now() + interval '1 hour','{"to":"active"}')""",
                  (str(aid), str(user['id'])))
        c.execute('alter table audit_logs enable trigger card664_record_event')
    assert _marcada_pela_equipe(api, aid) is False                     # registro ainda antigo
    with get_pool().connection() as c, c.transaction():
        c.execute(_backfill_sql())
    assert _marcada_pela_equipe(api, aid) is True
    with tx() as conn:
        row = one(conn, 'select activated_at from stripe_accounts where user_id=%s', (user['id'],))
    assert row['activated_at'] == _old_activated_at(user['id'])


@pytest.mark.parametrize('table,column', [('reservation_purchase_facts', 'confirmed_starts_at'),
                                          ('streamer_release_proofs', 'released_at')])
def test_registro_gravado_uma_vez_nao_aceita_alteracao(world, freeze, table, column):
    if table == 'reservation_purchase_facts':
        freeze(at(2, 5))
        buyer = login(make_user('fixo664'))
        assert pay(buyer, reserve(buyer, world, 30).json()['id']).status_code == 200
    else:
        admin, _ = admin_api('chefe664fixo')
        r = admin.post('/admin/streamers', json={'name': 'Fixo', 'platforms': ['twitch'], 'commission_bps': 1000})
        assert r.status_code == 201, r.text
        with tx() as conn:
            audit_event(conn, 'streamer.account_released', 'streamers', r.json()['id'])
    assert _count(f'select count(*) n from {table}') == 1
    with pytest.raises(psycopg.errors.RaiseException):
        with tx() as conn:
            conn.execute(f'update {table} set {column}=now()')


def _desativar_pelo_dono_apos_reabrir(aid):
    with tx() as conn:
        conn.execute("update psn_accounts set status='pending' where id=%s", (aid,))
    _desativar_pelo_dono(aid)


def test_tabelas_de_prova_sem_acesso_direto():
    names = ['psn_account_disable_proofs', 'reservation_purchase_facts', 'streamer_release_proofs']
    with tx() as conn:
        rows = all_(conn, """select c.relname, c.relrowsecurity,
                (select count(*) from aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
                   left join pg_roles r on r.oid=a.grantee
                  where a.grantee=0 or r.rolname in ('anon','authenticated')) as grants
              from pg_class c where c.relnamespace='public'::regnamespace and c.relname = any(%s)""", (names,))
    assert sorted(r['relname'] for r in rows) == names
    assert all(r['relrowsecurity'] and r['grants'] == 0 for r in rows)
