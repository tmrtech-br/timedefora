"""Card 601: candidatura pública de streamer, fila da equipe, convite e retenção."""
import re
from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import legal, streamer_applications

from conftest import Api, admin_api, login, make_user


@pytest.fixture
def admin(world):
    api, _ = admin_api('chefe_601')
    return api


def _terms(api):
    return api.get('/policies/streamer_terms').json()


def _apply(email='marina@exemplo.com', **extra):
    api = Api()
    body = {'name': 'Marina Costa', 'email': email, 'channel_url': f"twitch.tv/{email.split('@')[0]}", 'platforms': ['twitch'],
            'audience': '2k_10k', 'accept_terms': True, 'policy_version_id': _terms(api)['id'], **extra}
    return api.post('/streamer-applications', json=body)


def _rows():
    with tx() as conn:
        return all_(conn, 'select * from streamer_applications order by created_at, id')


def _mail(to):
    with tx() as conn:
        return one(conn, 'select * from dev_mailbox where to_address=%s order by id desc limit 1', (to,))


def _new_email_limits():
    with tx() as conn:
        conn.execute("delete from rate_limit_buckets where bucket_key like 'streamer-%%'")


def test_envio_grava_concordancia_sem_ip_em_claro_e_sem_email(world):
    r = _apply(whatsapp='(85) 90000-0101', message='oi')
    assert r.status_code == 200, r.text
    assert r.json() == {'ok': True}
    row, = _rows()
    assert row['status'] == 'new' and row['channel_url'] == 'https://twitch.tv/marina'
    assert row['whatsapp'] == '85900000101' and row['terms_version'] and row['terms_accepted_at']
    assert re.fullmatch(r'[0-9a-f]{64}', row['ip_hash'])
    assert _mail('marina@exemplo.com') is None
    with tx() as conn:
        keys = str(all_(conn, 'select bucket_key from rate_limit_buckets'))
    assert 'marina@' not in keys


@pytest.mark.parametrize('field,value', [
    ('channel_url', 'javascript://alert(1)/x'), ('channel_url', 'https://semcaminho.com'), ('email', 'marina@'),
    ('name', '<script>x</script>'), ('name', 'Marina 123'), ('whatsapp', '123'), ('whatsapp', '85abc900000101'),
    ('accept_terms', False), ('platforms', ['facebook']), ('platforms', []),
    ('platforms', ['twitch', 'youtube', 'kick', 'tiktok', 'other']),
    ('message', 'x' * 501), ('cpf', '00000000000'),
])
def test_validacao_no_servidor(world, field, value):
    assert _apply(**{field: value}).status_code == 422
    assert _rows() == []


def test_isca_responde_igual_e_nao_grava(world):
    r = _apply(website='http://spam')
    assert r.status_code == 200 and r.json() == {'ok': True} and _rows() == []


def test_limite_por_dia_por_ip_e_por_email(world):
    for i in range(3):
        assert _apply(f'p{i}@exemplo.com').status_code == 200
    assert _apply('outro@exemplo.com').status_code == 429      # mesmo IP


def test_repetido_vira_duplicada_com_a_mesma_resposta(world):
    first, second = _apply(), _apply()
    assert first.json() == second.json() == {'ok': True}
    assert sorted(r['status'] for r in _rows()) == ['duplicate', 'new']


def test_ate_4_plataformas_sem_repetir_e_nome_com_acento(world):
    r = _apply(name="João D'Ávila-Souza", platforms=['youtube', 'twitch', 'youtube', 'kick'])
    assert r.status_code == 200, r.text
    assert _rows()[0]['platforms'] == ['youtube', 'twitch', 'kick']


@pytest.mark.parametrize('email,channel', [
    ('outro@exemplo.com', 'https://www.twitch.tv/Marina.a/?utm=1'),       # mesmo canal
    ('ma.rina+live@gmail.com', 'kick.com/outro'),                        # mesma caixa do Gmail
])
def test_duplicada_automatica_responde_igual_liga_a_original_e_pode_voltar(admin, email, channel):
    assert _apply('marina@gmail.com', channel_url='twitch.tv/marina.a').json() == {'ok': True}
    assert _apply(email, channel_url=channel).json() == {'ok': True}
    original, = [r for r in _rows() if r['status'] == 'new']
    copy, = [r for r in _rows() if r['status'] == 'duplicate']
    assert copy['duplicate_auto'] and copy['duplicate_of'] == original['id']
    assert _mail(email) is None
    r = admin.post(f"/admin/streamers/applications/{copy['id']}/restore")
    assert r.status_code == 200, r.text
    assert [r['status'] for r in _rows()] == ['new', 'new']


def test_quem_ja_e_parceiro_vira_duplicada_ligada_ao_cadastro(admin):
    created = admin.post('/admin/streamers', json={'name': 'Parceira', 'platforms': ['twitch'], 'commission_bps': 1000,
                                                   'channel_url': 'https://www.twitch.tv/parceira/'})
    assert created.status_code == 201, created.text
    _apply('parceira@exemplo.com')
    row, = _rows()
    assert row['status'] == 'duplicate' and str(row['duplicate_streamer_id']) == created.json()['id']
    detail = admin.get(f"/admin/streamers/applications/{row['id']}").json()
    assert detail['original_streamer']['name'] == 'Parceira' and 'email_key' not in detail


def test_fila_exige_admin(admin):
    _apply()
    assert Api().get('/admin/streamers/applications').status_code == 401
    assert login(make_user('cliente601')).get('/admin/streamers/applications').status_code == 403
    listed = admin.get('/admin/streamers/applications')
    assert listed.status_code == 200, listed.text
    assert 'ip_hash' not in listed.json()[0]


def test_aprovar_so_cria_o_cadastro_e_o_convite_exige_comissao_cupom_e_mesmo_email(admin):
    _apply()
    app_id = _rows()[0]['id']
    r = admin.post(f'/admin/streamers/applications/{app_id}/approve', json={})
    assert r.status_code == 200, r.text
    url = f"/admin/streamers/{r.json()['streamer_id']}"
    assert _mail('marina@exemplo.com') is None

    def blocked():
        _new_email_limits()
        for path in ('invite', 'email'):
            response = admin.post(f'{url}/{path}')
            assert response.status_code == 409, response.text
        assert _mail('marina@exemplo.com') is None

    blocked()                                                   # sem comissão e sem cupom
    assert admin.patch(url, json={'commission_bps': 1000}).status_code == 200
    assert admin.post(f'{url}/invite').json()['code'] == 'awaiting_commission_coupon'     # falta o cupom
    coupon = admin.post('/admin/coupons', json={'code': 'MARINA10', 'discount_type': 'percent', 'discount_value': 10,
                                                'streamer_id': r.json()['streamer_id']})
    assert coupon.status_code in (200, 201), coupon.text
    _new_email_limits()
    sent = admin.post(f'{url}/invite')
    assert sent.status_code == 200, sent.text
    mail = _mail('marina@exemplo.com')
    assert 'aprovada' in mail['subject'] and '/alugue-seu-console' in mail['body_text']
    assert 'mesmo e-mail' in mail['body_text']
    code = re.search(r'código de convite: ([A-Z2-9-]{19})', mail['body_text']).group(1)

    other = login(make_user('outra_pessoa'))
    wrong = other.post('/streamer/redeem', json={'code': code})
    assert wrong.status_code == 403 and wrong.json()['code'] == 'email_mismatch'

    owner = make_user('marina')
    with tx() as conn:
        conn.execute("update users set email='marina@exemplo.com' where id=%s", (owner['id'],))
    owner['email'] = 'marina@exemplo.com'
    api = login(owner)
    ok = api.post('/streamer/redeem', json={'code': code})
    assert ok.status_code == 200, ok.text

    assert api.post('/me/owner-interest', json={'source': 'streamer'}).status_code == 200
    detail = admin.get(f'/admin/streamers/applications/{app_id}').json()
    assert detail['status'] == 'approved' and detail['owner_interest_at']
    with tx() as conn:
        assert one(conn, 'select invite_same_email from streamers where id=%s', (detail['streamer_id'],))['invite_same_email']
    assert [e['by_username'] for e in detail['events']].count('chefe_601') == 1
    assert admin.get(f"/admin/streamers/{detail['streamer_id']}").json()['owner_interest_at']
    again = admin.post(f'/admin/streamers/applications/{app_id}/reject', json={'reason': 'tarde demais'})
    assert again.status_code == 409


def test_recusa_manda_o_motivo_e_so_libera_nova_candidatura_depois_de_3_dias(admin, freeze):
    _apply()
    app_id = _rows()[0]['id']
    r = admin.post(f'/admin/streamers/applications/{app_id}/reject', json={'reason': 'canal <sem> jogos'})
    assert r.status_code == 200, r.text
    assert r.json()['email_sent'] is True
    mail = _mail('marina@exemplo.com')
    assert 'canal <sem> jogos' in mail['body_text'] and 'canal &lt;sem&gt; jogos' in mail['body_html']
    start = timeutil.now()
    _new_email_limits()
    freeze(start + timedelta(days=2))
    _apply()
    freeze(start + timedelta(days=3, minutes=1))
    _apply()
    assert sorted(r['status'] for r in _rows()) == ['new', 'rejected']      # a de 2 dias não foi gravada


def test_recusadas_e_duplicadas_sao_apagadas_depois_de_90_dias(admin, freeze):
    _apply()
    _apply()
    _apply('fica@exemplo.com')
    marina = next(r for r in _rows() if r['status'] == 'new' and r['email'] == 'marina@exemplo.com')
    admin.post(f"/admin/streamers/applications/{marina['id']}/reject", json={'reason': 'sem jogos'})
    freeze(timeutil.now() + timedelta(days=91))
    with tx() as conn:
        assert streamer_applications.purge(conn) == 2
    assert [r['email'] for r in _rows()] == ['fica@exemplo.com']


def test_nova_politica_cobre_candidatos_sem_exigir_novo_aceite(world):
    body = Api().get('/policies/privacy').json()['body']
    assert 'Candidatura a parceiro streamer' in body and '90 dias' in body and '{' not in body
    user = make_user('google601')
    with tx() as conn:
        conn.execute('update users set password_hash=null, adult_confirmed_at=now() where id=%s', (user['id'],))
        conn.execute("insert into linked_accounts(user_id, provider, provider_subject, link_type) values (%s,'google','g601','oauth')",
                     (user['id'],))
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context)
            select %s, id, 'signup' from policy_documents where (kind='terms' and is_current)
                or (kind='privacy' and not is_current and not requires_legal_review)''', (user['id'],))
        assert legal.terms_pending(conn, user['id']) is False
