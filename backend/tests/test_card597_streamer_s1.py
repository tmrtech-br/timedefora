"""Card 597 (S1): vínculo do streamer por convite, recebedor único, termos e autorização de proprietário."""
import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.db import all_, insert, one, tx
from app.services import account_deletion, legal, streamer_email, streamer_link, stripe_accounts, stripe_readiness, streamers

from conftest import Api, admin_api, at, login, make_user
from test_card499_streamers import _buy, _play, _setup
from test_repasses import _real_sale

ROOT = Path(__file__).resolve().parents[2]
PIX = {'pix_key_type': 'email', 'pix_key': 'pix@exemplo.com'}


@pytest.fixture
def admin(world):
    api, _ = admin_api('chefe_s1')
    return api


def _streamer(api, name, email, **extra):
    r = api.post('/admin/streamers', json={'name': name, 'platforms': ['twitch'], 'commission_bps': 1000,
                                           'email': email, **PIX, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _mail(email) -> str:
    with tx() as conn:
        row = one(conn, 'select body_text from dev_mailbox where to_address=%s order by id desc limit 1', (email,))
    return row['body_text']


def _code(email) -> str:
    return re.search(r'código de convite: ([A-Z2-9-]{19})', _mail(email)).group(1)


def _invite(api, streamer) -> str:
    r = api.post(f"/admin/streamers/{streamer['id']}/invite")
    assert r.status_code == 200, r.text
    assert r.json() == {'ok': True}                     # o código nunca volta pela API
    return _code(streamer['email'])


def _row(streamer):
    with tx() as conn:
        return one(conn, 'select * from streamers where id=%s', (streamer['id'],))


def _linked(admin, username, name=None, **extra):
    email = f'{username}@canal.com'
    streamer = _streamer(admin, name or username.title(), email, **extra)
    user = make_user(username)
    api = login(user)
    r = api.post('/streamer/redeem', json={'code': _invite(admin, streamer)})
    assert r.status_code == 200, r.text
    return streamer, user, api


def _accept(api):
    terms = api.get('/streamer/access').json()['terms']
    return api.post('/streamer/terms/accept', json={
        'policy_version_id': terms['id'], 'text_hash': terms['text_hash'], 'password': 'SenhaForte123',
        'accepted_sections': list(range(terms['body'].count('\n## ')))})


def test_codigo_vincula_uma_vez_e_so_o_hash_fica_no_banco(admin):
    streamer = _streamer(admin, 'Fulana', 'fulana@canal.com')
    code = _invite(admin, streamer)
    assert _row(streamer)['user_id'] is None            # e-mail igual já não basta
    with tx() as conn:
        stored = str(all_(conn, 'select * from streamer_invites'))
        logs = str(all_(conn, "select details, reason from audit_logs"))
    secret = code.replace('-', '')[6:]
    assert secret not in stored and secret not in logs and code not in logs
    user = make_user('fulana_pessoa')                   # e-mail diferente do cadastro: o código é o que vale
    api = login(user)
    assert api.get('/streamer/access').json() == {'linked': False, 'same_as_owner_pix': None}
    assert api.post('/streamer/redeem', json={'code': code.lower().replace('-', ' ')}).status_code == 200
    row = _row(streamer)
    assert (row['user_id'], row['linked_via']) == (user['id'], 'invite') and row['linked_at']
    listed = admin.get('/admin/streamers').json()['items'][0]
    assert (listed['access'], listed['linked_username']) == ('linked', 'fulana_pessoa')
    other = login(make_user('outra_pessoa')).post('/streamer/redeem', json={'code': code})
    assert (other.status_code, other.json()['code']) == (422, 'invalid_invite')
    with tx() as conn:
        assert one(conn, "select count(*) n from notifications where event_code='streamer_access'")['n'] == 2


def test_codigo_vencido_substituido_ou_inexistente_da_a_mesma_resposta(admin, freeze):
    freeze(at(2, 8, 0))
    admin, _ = admin_api('chefe_prazo')
    streamer = _streamer(admin, 'Prazo', 'prazo@canal.com')
    old, new = _invite(admin, streamer), _invite(admin, streamer)
    api = login(make_user('pessoa_prazo'))
    answers = [api.post('/streamer/redeem', json={'code': c}) for c in (old, 'AAAA-AAAA-AAAA-AAAA')]
    freeze(at(9, 8, 1))
    api = login(make_user('pessoa_prazo2'))
    answers.append(api.post('/streamer/redeem', json={'code': new}))
    assert {(a.status_code, a.json()['code'], a.json()['detail']) for a in answers} == {
        (422, 'invalid_invite', answers[0].json()['detail'])}
    assert _row(streamer)['user_id'] is None


def test_tentativas_bloqueiam_o_convite_e_a_pessoa(admin, freeze):
    freeze(at(2, 8, 0))
    admin, _ = admin_api('chefe_tent')
    streamer = _streamer(admin, 'Tentativas', 'tent@canal.com')
    code = _invite(admin, streamer)
    wrong = code[:-1] + ('A' if code[-1] != 'A' else 'B')
    for n in range(5):
        api = login(make_user(f'curioso{n}'))
        assert api.post('/streamer/redeem', json={'code': wrong}).status_code == 422
    owner = login(make_user('dona_do_codigo'))
    assert owner.post('/streamer/redeem', json={'code': code}).json()['code'] == 'invalid_invite'   # convite travado
    for _ in range(4):
        owner.post('/streamer/redeem', json={'code': wrong})
    assert owner.post('/streamer/redeem', json={'code': code}).status_code == 429                   # pessoa travada
    freeze(at(2, 8, 31))
    assert login(make_user('depois')).post('/streamer/redeem', json={'code': code}).status_code == 200


def test_equipe_email_nao_confirmado_e_segundo_cadastro_nao_vinculam(admin):
    streamer = _streamer(admin, 'Alvo', 'alvo@canal.com')
    code = _invite(admin, streamer)
    r = admin.post('/streamer/redeem', json={'code': code})
    assert (r.status_code, r.json()['code']) == (403, 'staff_not_allowed')
    assert login(make_user('sem_confirmar', verified=False)).post('/streamer/redeem', json={'code': code}).status_code == 403
    _, _, api = _linked(admin, 'ja_tem')
    r = api.post('/streamer/redeem', json={'code': code})
    assert (r.status_code, r.json()['code']) == (409, 'already_linked')
    assert _row(streamer)['user_id'] is None


def test_recebedor_e_somente_a_conta_vinculada(admin):
    owner = make_user('dono_conta', roles=('client', 'owner'))
    streamer = _streamer(admin, 'Regra', 'regra@canal.com', owner_user_id=str(owner['id']))
    make_user('mesmo_email', email='regra@canal.com')
    with tx() as conn:
        assert stripe_readiness.streamer_user(conn, streamer['id']) is None
    api = login(make_user('quem_recebe'))
    assert api.post('/streamer/redeem', json={'code': _invite(admin, streamer)}).status_code == 200
    with tx() as conn:
        user_id = stripe_readiness.streamer_user(conn, streamer['id'])
        assert user_id == _row(streamer)['user_id'] != owner['id']
        assert stripe_accounts.is_payee(conn, user_id)
    other = make_user('novo_dono', roles=('client', 'owner'))
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'owner_user_id': str(other['id'])}).status_code == 200
    assert _row(streamer)['user_id'] == user_id         # conta de proprietário não troca o recebedor


def test_antifraude_considera_a_conta_vinculada(admin):
    streamer, user, _ = _linked(admin, 'fraude')
    with tx() as conn:
        row = one(conn, 'select * from streamers where id=%s', (streamer['id'],))
        assert streamers.owns_console(conn, row, user['id'])
        assert 'linked_account' in streamers.own_console_reasons(conn, row, user['id'])


def test_trocar_email_desfaz_vinculo_e_convite_com_aviso(admin):
    streamer, user, api = _linked(admin, 'muda')
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': 'outro@canal.com'})
    assert r.status_code == 200, r.text
    assert _row(streamer)['user_id'] is None
    assert api.get('/streamer/access').json() == {'linked': False, 'same_as_owner_pix': None}
    pending = _streamer(admin, 'Pendente', 'pendente@canal.com')
    code = _invite(admin, pending)
    admin.patch(f"/admin/streamers/{pending['id']}", json={'email': 'pendente2@canal.com'})
    assert login(make_user('atrasado')).post('/streamer/redeem', json={'code': code}).status_code == 422
    with tx() as conn:
        assert one(conn, "select reason from audit_logs where action='streamer.unlinked'")['reason'] == 'E-mail do cadastro alterado'


def test_desvincular_exige_motivo_audita_e_avisa(admin):
    streamer, user, _ = _linked(admin, 'sai')
    url = f"/admin/streamers/{streamer['id']}/unlink"
    assert admin.post(url, json={'reason': ''}).status_code == 422
    assert admin.post(url, json={'reason': 'Conta errada'}).status_code == 200
    assert _row(streamer)['user_id'] is None
    assert admin.post(url, json={'reason': 'De novo'}).json()['code'] == 'not_linked'
    with tx() as conn:
        assert one(conn, "select count(*) n from notifications where user_id=%s and event_code='streamer_access'",
                   (user['id'],))['n'] == 2


def test_dois_streamers_e_um_dono_streamer_so_veem_o_proprio(admin):
    _, _, a = _linked(admin, 'canal_a', 'Canal A')
    _, _, b = _linked(admin, 'canal_b', 'Canal B', owner_authorized=True)
    owner = make_user('dono_c', roles=('client', 'owner'))
    c_streamer = _streamer(admin, 'Canal C', 'c@canal.com')
    c = login(owner)
    assert c.post('/streamer/redeem', json={'code': _invite(admin, c_streamer)}).status_code == 200
    views = [api.get('/streamer/access').json() for api in (a, b, c)]
    assert [v['name'] for v in views] == ['Canal A', 'Canal B', 'Canal C']
    assert [(v['owner_authorized'], v['is_owner']) for v in views] == [(False, False), (True, False), (False, True)]
    assert a.get('/streamer/access?user_id=' + str(owner['id'])).json()['name'] == 'Canal A'
    for api in (a, b, c):
        assert api.get('/admin/streamers').status_code == 403
    assert Api().get('/streamer/access').status_code == 401


def test_termos_obrigatorios_antes_do_cadastro_de_recebimento(admin):
    _, user, api = _linked(admin, 'termos')
    with tx() as conn:
        assert streamer_link.terms_pending(conn, user['id'])
    access = api.get('/streamer/access').json()
    assert access['terms']['version'] == '1.3' and not access['terms']['accepted_at']
    body = access['terms']['body']
    assert '24 horas' in body and '{' not in body          # gateway padrão: repasse por Pix
    partial = api.post('/streamer/terms/accept', json={'policy_version_id': access['terms']['id'], 'accepted_sections': [0],
                                                       'password': 'SenhaForte123', 'text_hash': access['terms']['text_hash']})
    assert partial.json()['code'] == 'acceptance_required'
    assert _accept(api).status_code == 200
    assert _accept(api).status_code == 200               # repetir não duplica
    with tx() as conn:
        rows = all_(conn, "select * from policy_acceptances where context='streamer_enrollment' and user_id=%s", (user['id'],))
        assert len(rows) == 1 and rows[0]['ip'] and rows[0]['details']['version'] == '1.3'
        assert not streamer_link.terms_pending(conn, user['id'])
    assert api.get('/streamer/access').json()['terms']['accepted_at']


def test_email_de_boas_vindas_leva_codigo_e_botao_de_aluguel(admin):
    coupon = {'code': 'DEMO10', 'discount_type': 'percent', 'discount_value': 10, 'valid_from': None, 'valid_until': None}
    base = {'name': 'Demo', 'commission_bps': 1000, 'destination_masked': None}
    rule = legal.streamer_payout_rule({'payment_gateway': 'mercadopago'})
    _, text, html = streamer_email.message({**base, 'owner_authorized': False}, coupon, rule, 'ABCD-EFGH-JKLM-NPQR')
    for part in (text, html):
        assert 'ABCD-EFGH-JKLM-NPQR' in part and '/streamer' in part
        assert 'Tenho vontade de alugar' in part and '/alugue-seu-console' in part
        assert 'stripe.com' not in part
    _, text, html = streamer_email.message({**base, 'owner_authorized': True}, coupon, rule)
    for part in (text, html):
        assert 'Tenho vontade de alugar' not in part and '/alugue-seu-console' not in part
        assert 'já foi liberado' in part and 'primeiro acesso ao menu Cadastro' in part
        assert 'código de convite' not in part


_REGRA = ('Liberada 7 dias depois da aprovação do pagamento e somente depois de a sessão terminar sem incidente '
          '(mínimo de 24 horas após a sessão). Pelo Stripe, o envio é no repasse semanal de ')


@pytest.mark.parametrize(('settings_values', 'expected'), [
    ({'payment_gateway': 'mercadopago'}, _REGRA + 'segunda-feira, 10h, horário de Brasília.'),
    ({'payment_gateway': 'stripe', 'stripe_payout_weekday': 5, 'stripe_payout_hour': 18}, _REGRA + 'sábado, 18h,'),
    ({'payment_gateway': 'stripe', 'payments_live': True}, _REGRA + 'segunda-feira, 10h,'),
])
def test_prazo_unico_de_7_dias_no_email_e_nos_termos(admin, settings_values, expected):
    from psycopg.types.json import Jsonb
    with tx() as conn:
        for key, value in settings_values.items():
            conn.execute('insert into global_settings(key, value) values (%s,%s) '
                         'on conflict (key) do update set value=excluded.value', (key, Jsonb(value)))
    from app.services.settings_store import invalidate_settings_snapshots
    invalidate_settings_snapshots()
    streamer = _streamer(admin, 'Prazo real', 'real@canal.com')
    assert admin.post('/admin/coupons', json={'code': 'REAL10', 'discount_type': 'percent', 'discount_value': 10,
                                              'streamer_id': streamer['id'], 'per_user_limit': 5}).status_code == 201
    assert admin.post(f"/admin/streamers/{streamer['id']}/email").status_code == 200
    with tx() as conn:
        terms = streamer_link.current_terms(conn)['body']
    for text in (_mail('real@canal.com'), terms):
        assert expected in text and 'Liberada 24' not in text


def test_falha_no_envio_mantem_o_codigo_anterior(admin, monkeypatch):
    streamer = _streamer(admin, 'Falha', 'falha@canal.com')
    code = _invite(admin, streamer)

    def boom(*args, **kwargs):
        raise RuntimeError('smtp')

    monkeypatch.setattr(streamer_email, 'send_email', boom)
    assert admin.post(f"/admin/streamers/{streamer['id']}/invite").status_code == 502
    with tx() as conn:
        assert one(conn, 'select count(*) n from streamer_invites')['n'] == 1
    assert login(make_user('segue_valendo')).post('/streamer/redeem', json={'code': code}).status_code == 200


def test_conta_excluida_perde_o_vinculo(admin):
    streamer, user, _ = _linked(admin, 'exclui')
    with tx() as conn:
        row = one(conn, 'select * from users where id=%s', (user['id'],))
        account_deletion._minimize(conn, row, None)
    assert _row(streamer)['user_id'] is None


def test_migracao_preenche_so_o_que_a_regra_antiga_resolve_sem_duvida(world):
    staff = make_user('equipe_m', roles=('client', 'admin'))
    owner = make_user('dono_m', roles=('client', 'owner'))
    by_email = make_user('email_m', email='m1@canal.com')
    twice = make_user('duplo_m', email='dup@canal.com')
    make_user('pendente_m', email='m3@canal.com', verified=False)
    with tx() as conn:
        def add(name, email=None, owner_id=None, status='active'):
            return insert(conn, 'streamers', {'name': name, 'platforms': ['kick'], 'commission_bps': 0,
                                              'email': email, 'owner_user_id': owner_id, 'status': status})['id']

        expected = {
            add('Por email', 'm1@canal.com'): by_email['id'],
            add('Por dono', 'm1b@canal.com', owner['id']): owner['id'],
            add('Equipe', owner_id=staff['id']): None,
            add('Duplo 1', 'dup@canal.com'): None,
            add('Duplo 2', 'x@canal.com', twice['id']): None,
            add('Sem confirmar', 'm3@canal.com'): None,
            add('Arquivado', 'dup@canal.com', status='archived'): twice['id'],
        }
        sql = (ROOT / 'backend/migrations/142_streamer_vinculo_termos.sql').read_text(encoding='utf-8')
        conn.execute(sql.split('-- BACKFILL-INICIO')[1].split('-- BACKFILL-FIM')[0])
        rows = {r['id']: (r['user_id'], r['linked_via']) for r in all_(conn, 'select * from streamers')}
    assert rows == {sid: (uid, 'migration' if uid else None) for sid, uid in expected.items()}


def test_relatorio_de_conferencia_e_somente_leitura(world):
    import psycopg

    from conftest import TEST_DB
    sql = (ROOT / 'scripts/sql/streamer_vinculos_conferencia.sql').read_text(encoding='utf-8')
    body = '\n'.join(line for line in sql.splitlines() if not line.startswith('--'))
    make_user('rel', email='rel@canal.com')
    with tx() as conn:
        insert(conn, 'streamers', {'name': 'Relatorio', 'platforms': ['kick'], 'commission_bps': 0, 'email': 'rel@canal.com'})
    assert 'begin transaction read only' in body and body.rstrip().endswith('rollback;')
    query = body.split('begin transaction read only;')[1].split('rollback;')[0]
    with psycopg.connect(TEST_DB) as conn:
        conn.execute('set transaction read only')
        row = conn.execute(query).fetchone()
    assert row[0] == 'Relatorio' and row[9] == 'VINCULA'    # colunas da conta entraram antes


# ------------------------------------------------------------------ correções da revisão (pareceres A e B)
def test_email_trocado_por_fora_desfaz_o_vinculo(admin):
    """A API anterior não conhece o vínculo: o gatilho da migração o desfaz mesmo assim."""
    streamer, _, _ = _linked(admin, 'gatilho')
    with tx() as conn:
        conn.execute('update streamers set email=%s where id=%s', ('GATILHO@canal.com', streamer['id']))
    assert _row(streamer)['user_id'] is not None                       # só mudou a caixa
    with tx() as conn:
        conn.execute('update streamers set email=%s where id=%s', ('novo@canal.com', streamer['id']))
    row = _row(streamer)
    assert row['user_id'] is None and row['linked_at'] is None and row['payout_blocked_at']


def test_desvinculado_nao_recebe_pix_ate_novo_vinculo_ou_nova_chave(admin):
    streamer, _, _ = _linked(admin, 'pixbloq')
    url = f"/admin/streamers/{streamer['id']}"
    assert admin.post(f'{url}/unlink', json={'reason': 'Conta errada'}).status_code == 200
    assert admin.get(url).json()['payout_blocked'] is True
    body = {'expected_amount_cents': 100, 'expected_pix_updated_at': admin.get(url).json()['pix_updated_at'], 'paid_on': '2026-12-02', 'idempotency_key': 'desvinculado-1'}
    assert admin.post(f'{url}/payouts', json=body).json()['code'] == 'unlinked_blocked'
    assert admin.patch(url, json=PIX).status_code == 200
    assert admin.get(url).json()['payout_blocked'] is False
    body['expected_pix_updated_at'] = admin.get(url).json()['pix_updated_at']
    assert admin.post(f'{url}/payouts', json=body).json()['code'] == 'nothing_to_pay'


def test_proprietario_de_console_tambem_aceita_os_termos_de_streamer(admin, world):
    _, user, _ = _linked(admin, 'donoduplo')
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
        assert streamer_link.terms_pending(conn, user['id'])


def test_quem_ja_e_proprietario_nao_recebe_convite_para_alugar(admin):
    owner = make_user('ja_dono', roles=('client', 'owner'))
    streamer = _streamer(admin, 'Ja Dono', 'jadono@canal.com', owner_user_id=str(owner['id']), owner_authorized=True)
    assert admin.post('/admin/coupons', json={'code': 'DONO10', 'discount_type': 'percent', 'discount_value': 10,
                                              'streamer_id': streamer['id'], 'per_user_limit': 5}).status_code == 201
    assert admin.post(f"/admin/streamers/{streamer['id']}/email").status_code == 200
    text = _mail('jadono@canal.com')
    assert 'Tenho vontade de alugar' not in text and 'termos serão pedidos' not in text


def test_conta_sem_senha_e_avisada_para_criar_uma(admin):
    _, user, api = _linked(admin, 'soGoogle')
    with tx() as conn:
        conn.execute('update users set password_hash=null where id=%s', (user['id'],))
    assert _accept(api).json()['code'] == 'password_not_set'

@pytest.mark.parametrize(('when', 'payable'), [(at(8, 8), False), (at(9, 8), True)])
def test_pix_espera_7_dias_desde_a_aprovacao(world, freeze, when, payable):
    """Venda aprovada em 02/12 às 08:00: no 6º dia ainda não sai; no 7º sai."""
    _assert_payable(world, freeze, when, payable)


@pytest.mark.parametrize(('when', 'payable'), [(at(3, 7), False), (at(3, 9), True)])
def test_pix_espera_24_horas_da_sessao_mesmo_com_pagamento_antigo(world, freeze, when, payable):
    _assert_payable(world, freeze, when, payable, approved_at=at(2, 8) - timedelta(days=10))


def _assert_payable(world, freeze, when, payable, approved_at=None):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)                                    # sem isto a venda é de teste e fica fora dos saldos reais
    if approved_at:
        with tx() as conn:
            conn.execute('update payments set approved_at=%s, created_at=%s where reservation_id=%s',
                         (approved_at, approved_at, rid))
            conn.execute("update global_settings set value=to_jsonb(%s::text) where key='payments_real_since'",
                         ((approved_at - timedelta(hours=1)).isoformat(),))
    freeze(when)
    boss, _ = admin_api('chefe_prazo')
    item = boss.get(f"/admin/streamers/{streamer['id']}").json()
    assert (item['available_cents'], item['pending_cents']) == ((300, 0) if payable else (0, 300))
    r = boss.post(f"/admin/streamers/{streamer['id']}/payouts",
                  json={'expected_amount_cents': 300, 'expected_pix_updated_at': item['pix_updated_at'], 'paid_on': '2026-12-02', 'idempotency_key': 'borda-prazo-1'})
    assert (r.status_code == 201) is payable, r.text
