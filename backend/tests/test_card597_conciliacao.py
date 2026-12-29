"""Card 597 (pacote 6): conciliação (só leitura, superadmin) e relatório semanal do lote."""
import pytest

from app.config import settings
from app.core.db import all_, one, tx
from app.services import stripe_payouts, stripe_provider, stripe_reconciliation, stripe_splits
from conftest import admin_api, login, make_user
from test_card597_lote import _schedule, sem_lotes_antigos  # noqa: F401 (fixture automática)
from test_card597_reversao import FakeReversals
from test_card597_split import LATER, WHSEC, _account, _refund, _sale, _sql, _transfer


class FakeAccounts(FakeReversals):
    """Acrescenta saldo, depósitos e a listagem geral de transferências."""

    def __init__(self):
        super().__init__()
        self.failed_payouts, self.more, self.down = {}, False, False

    def __call__(self, method, url, *, headers, data=None, params=None, timeout=None, json=None):
        path = url.removeprefix('https://api.stripe.com/v1')
        if method == 'GET' and path in ('/balance', '/payouts', '/transfers') and self.down:
            return self._status(500)
        if method == 'GET' and path == '/balance':
            return self._ok({'available': [{'currency': 'brl', 'amount': 500}], 'pending': [{'currency': 'brl', 'amount': 70}]})
        if method == 'GET' and path == '/payouts':
            account = headers.get('Stripe-Account')
            rows = self.failed_payouts.get(account, []) if account else [{'amount': 250, 'status': 'paid', 'arrival_date': 1}]
            return self._ok({'data': rows, 'has_more': False})
        if method == 'GET' and path == '/transfers' and 'transfer_group' not in (params or {}):
            rows = [{**t, 'amount_reversed': sum(r['amount'] for r in self.reversals.get(t['id'], []))}
                    for t in self.transfers]
            return self._ok({'data': rows, 'has_more': self.more})
        return super().__call__(method, url, headers=headers, data=data, params=params, timeout=timeout)

    def _status(self, status):
        from types import SimpleNamespace
        return SimpleNamespace(status_code=status, json=lambda: {})


@pytest.fixture
def connect(monkeypatch):
    fake = FakeAccounts()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    stripe_reconciliation._last.clear()
    return fake


def _ready(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    return sale


def _paid(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_conciliacao')
    assert _transfer(sale).status_code == 200
    return sale, api


def _batch(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_relatorio')
    _schedule(LATER)
    assert stripe_payouts.run_due() == 1
    with tx() as conn:
        batch = one(conn, 'select id from stripe_batches where report is not null')   # o vazio anterior não tem
    return sale, api, batch


PATHS = ['/admin/stripe-reconciliation', '/admin/stripe-reconciliation/stripe',
         '/admin/stripe-batches/00000000-0000-0000-0000-000000000000/report']


def test_so_superadmin(world, freeze, connect, monkeypatch):
    _paid(world, freeze, connect, monkeypatch)
    others = [admin_api('adm_fin', 'admin')[0], admin_api('operador_x', 'operator')[0], login(make_user('qualquer'))]
    for api in others:
        for path in PATHS:
            assert api.get(path).status_code == 403, path


def test_conciliacao_sem_diferenca(world, freeze, connect, monkeypatch):
    _, api = _paid(world, freeze, connect, monkeypatch)
    body = api.get('/admin/stripe-reconciliation/stripe').json()
    assert (body['available_cents'], body['pending_cents'], body['differences'], body['partial']) == (500, 70, [], False)
    assert body['payouts'][0]['amount_cents'] == 250 and body['account_failures'] == []


def test_as_quatro_diferencas_e_deposito_com_falha(world, freeze, connect, monkeypatch):
    _, api = _paid(world, freeze, connect, monkeypatch)
    owner, streamer = sorted(connect.transfers, key=lambda t: -t['amount'])
    owner['amount'] = 299                                                      # valor
    connect.reversals[owner['id']] = [{'id': 'trr_x', 'amount': 10, 'metadata': {}}]   # revertido
    connect.transfers.remove(streamer)                                         # registrada e não encontrada
    connect.transfers.append({**owner, 'id': 'tr_solta', 'amount': 5, 'transfer_group': 'outra'})   # sem registro
    with tx() as conn:
        account = one(conn, 'select account_id from stripe_accounts limit 1')['account_id']
    connect.failed_payouts[account] = [{'amount': 40, 'status': 'failed', 'failure_code': 'account_closed'}]
    original = connect.__class__.__call__

    def missing(self, method, url, **kwargs):
        if url.endswith(f"/transfers/{streamer['id']}"):
            return self._status(404)
        return original(self, method, url, **kwargs)

    monkeypatch.setattr(connect.__class__, '__call__', missing)
    body = api.get('/admin/stripe-reconciliation/stripe').json()
    assert sorted(d['kind'] for d in body['differences']) == ['nao_encontrada', 'revertido', 'sem_registro', 'valor']
    assert [f['amount_cents'] for f in body['account_failures']] == [40]


def test_lista_cortada_e_parcial_e_stripe_fora_e_erro(world, freeze, connect, monkeypatch):
    _, api = _paid(world, freeze, connect, monkeypatch)
    connect.more = True
    assert api.get('/admin/stripe-reconciliation/stripe').json()['partial'] is True
    connect.more, connect.down = False, True
    stripe_reconciliation._last.clear()
    r = api.get('/admin/stripe-reconciliation/stripe')
    assert r.status_code == 502 and 'differences' not in r.json()


def test_pendencias(world, freeze, connect, monkeypatch):
    sale, api = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    from app.services import stripe_recovery
    stripe_recovery.recover(sale.pid)
    _sql("update stripe_accounts set status='restricted' where user_id=%s", sale.owner['id'])
    _sql("""insert into stripe_divergences(transfer_id, payment_id, roles, amount_cents) values ('tr_y', %s, 'owner', 7)""",
         sale.pid)
    body = api.get('/admin/stripe-reconciliation').json()
    assert sorted(d['cents'] for d in body['debts']) == [100, 300]
    assert [a['status'] for a in body['accounts']] == ['restricted']
    assert [d['transfer_id'] for d in body['divergences']] == ['tr_y']
    assert body['stuck'] == [] and body['reversals'] == [] and body['batch_failures'] == []


def test_relatorio_e_fotografia_e_aviso_unico_sem_dado_pessoal(world, freeze, connect, monkeypatch):
    sale, api, batch = _batch(world, freeze, connect, monkeypatch)
    report = api.get(f"/admin/stripe-batches/{batch['id']}/report").json()
    assert report['totals'] == {'sales_sent': 1, 'sales_held': 0, 'sales_failed': 0, 'sent_cents': 400,
                                'offset_cents': 0, 'held_cents': 0}
    assert sorted(p['sent_cents'] for p in report['people']) == [100, 300]
    text = str(report)
    assert '@' not in text and 'acct_' not in text and str(sale.owner['id']) not in text
    _refund(sale, connect, 900)                       # os dados mudam depois: o relatório não
    stripe_splits.record_due()
    stripe_payouts.run_due()
    assert api.get(f"/admin/stripe-batches/{batch['id']}/report").json() == report
    with tx() as conn:
        mails = all_(conn, """select user_id, payload::text p from notification_deliveries
                               where event_code='stripe_batch_report' and channel='email' """)
        assert len(mails) == len(stripe_splits.superadmins(conn))
    assert all(sale.owner['username'] not in m['p'] and sale.person['username'] not in m['p'] for m in mails)
    listed = api.get('/admin/stripe-batches').json()
    assert [b['id'] for b in listed if b['has_report']] == [str(batch['id'])]


def test_lote_sem_venda_nao_gera_relatorio(world, freeze, connect, monkeypatch):
    _schedule(LATER)
    freeze(LATER)
    stripe_payouts.run_due()
    with tx() as conn:
        assert all(r['report'] is None for r in all_(conn, 'select report from stripe_batches'))
        assert stripe_reconciliation.batch_report(conn, '00000000-0000-0000-0000-000000000000') is None


def test_streamer_sem_conta_entra_no_retido_do_relatorio(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_sem_conta')
    _sql("update streamers set email='ninguem@exemplo.invalid', user_id=null, linked_at=null, linked_via=null")
    _schedule(LATER)
    stripe_payouts.run_due()
    with tx() as conn:
        batch = one(conn, 'select id from stripe_batches where report is not null')
    report = api.get(f"/admin/stripe-batches/{batch['id']}/report").json()
    assert report['unlinked_held_cents'] == 100 and report['totals']['held_cents'] == 100, report
    assert report['totals']['sent_cents'] == 300 and api.get('/admin/stripe-reconciliation').json()['held'][0]['cents'] == 100


def test_envio_pelo_botao_com_lote_aberto_entra_na_lista_de_vendas(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_botao')
    freeze(LATER)
    with tx() as conn:
        batch = one(conn, 'insert into stripe_batches(slot, created_at) values (%s,%s) returning id, slot, created_at',
                    (LATER, LATER))
    assert _transfer(sale).status_code == 200
    stripe_payouts._finish(batch)
    report = api.get(f"/admin/stripe-batches/{batch['id']}/report").json()
    assert report['totals']['sent_cents'] == 400 and report['totals']['sales_sent'] == 1, report
    assert [s['status'] for s in report['sales']] == ['sent']


def test_venda_estornada_sai_do_retido(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_estorno')
    _sql("update stripe_accounts set status='restricted'")
    connect.capability = {}
    assert _transfer(sale).status_code == 200
    assert api.get('/admin/stripe-reconciliation').json()['held']
    _refund(sale, connect, 900)
    stripe_splits.record_due()
    assert api.get('/admin/stripe-reconciliation').json()['held'] == []


def test_conta_recusada_nao_derruba_e_outro_ambiente_nao_e_diferenca(world, freeze, connect, monkeypatch):
    _, api = _paid(world, freeze, connect, monkeypatch)
    connect.transfers.append({'id': 'tr_outro', 'amount': 5, 'destination': 'acct_x',
                              'transfer_group': 'payment:x', 'metadata': {'payment_id': 'de-outro-lugar'}})
    connect.transfers[0]['destination'] = 'acct_errada'
    original = connect.__class__.__call__

    def refuse(self, method, url, **kwargs):
        if url.endswith('/payouts') and kwargs['headers'].get('Stripe-Account'):
            return self._status(403)
        return original(self, method, url, **kwargs)

    monkeypatch.setattr(connect.__class__, '__call__', refuse)
    body = api.get('/admin/stripe-reconciliation/stripe').json()
    assert body['partial'] is True and len(body['unread_accounts']) == 2 and body['foreign'] == 1
    assert [d['kind'] for d in body['differences']] == ['destino']


def test_limite_cache_e_auditoria(world, freeze, connect, monkeypatch):
    _, api = _paid(world, freeze, connect, monkeypatch)
    before = len(connect.calls)
    for _ in range(6):
        assert api.get('/admin/stripe-reconciliation/stripe').status_code == 200
    used = len(connect.calls) - before
    assert api.get('/admin/stripe-reconciliation/stripe').status_code == 429
    assert len(connect.calls) - before == used
    with tx() as conn:
        assert one(conn, "select count(*) n from audit_logs where action='payment.stripe_reconciliation_checked'")['n'] == 6


def test_nome_no_relatorio_segue_a_conta(world, freeze, connect, monkeypatch):
    sale, api, batch = _batch(world, freeze, connect, monkeypatch)
    _sql("update users set username='removido_um' where id=%s", sale.owner['id'])
    report = api.get(f"/admin/stripe-batches/{batch['id']}/report").json()
    assert 'removido_um' in [p['username'] for p in report['people']]


def test_retida_no_lote_e_enviada_pelo_botao_conta_como_enviada(world, freeze, connect, monkeypatch):
    sale = _ready(world, freeze, connect, monkeypatch)
    api, _ = admin_api('chefe_retida')
    freeze(LATER)
    with tx() as conn:
        batch = one(conn, 'insert into stripe_batches(slot, created_at) values (%s,%s) returning id, slot, created_at',
                    (LATER, LATER))
    active, connect.capability = dict(connect.capability), {}
    stripe_payouts._send(batch['id'], sale.pid, 'Repasse semanal de teste')
    with tx() as conn:
        assert one(conn, 'select status from stripe_batch_items')['status'] == 'held'
    connect.capability = active
    _sql("update stripe_accounts set status='active'")
    assert _transfer(sale).status_code == 200
    stripe_payouts._finish(batch)
    report = api.get(f"/admin/stripe-batches/{batch['id']}/report").json()
    totals = report['totals']
    assert (totals['sales_sent'], totals['sales_held'], totals['sent_cents'], totals['held_cents']) == (1, 0, 400, 0), report
    assert report['sales'] == [{'reservation_code': report['sales'][0]['reservation_code'], 'status': 'sent', 'reason': None}]
