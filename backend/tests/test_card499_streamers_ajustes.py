"""Card 499, correções pedidas pelo dono: Pix por tipo, números, status do cupom e layout do e-mail."""
import pytest

from app.services import streamer_email, legal

from conftest import admin_api, at, make_user
from test_card499_streamers import _coupon, _setup, _streamer

BASE = {'name': 'Ciclana', 'platforms': ['twitch'], 'commission_bps': 1000}


@pytest.fixture()
def admin(world, freeze):
    freeze(at(2, 7, 0))
    return admin_api('chefe_st')[0]


@pytest.mark.parametrize(('kind', 'key', 'word'), [
    ('cpf', '123.456.789-00', 'CPF'), ('cnpj', '11.222.333/0001-00', 'CNPJ'), ('email', 'sem-arroba', 'e-mail'),
    ('phone', '+5500912345678', 'Telefone'), ('evp', '1234', 'aleatória'),
])
def test_chave_pix_invalida_diz_qual_tipo(admin, kind, key, word):
    r = admin.post('/admin/streamers', json={**BASE, 'pix_key_type': kind, 'pix_key': key})
    assert (r.status_code, r.json()['code']) == (422, 'invalid_pix_key'), r.text
    assert word in r.json()['detail'], r.text


def test_tipo_sem_chave_nao_e_ignorado(admin):
    r = admin.post('/admin/streamers', json={**BASE, 'pix_key_type': 'cpf'})
    assert (r.status_code, r.json()['code']) == (422, 'invalid_pix_key'), r.text
    streamer = _streamer(admin)
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'pix_key_type': 'phone'})
    assert (r.status_code, r.json()['code']) == (422, 'invalid_pix_key'), r.text


def test_editar_outro_campo_mantem_a_chave_pix(admin):
    streamer = _streamer(admin)
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'contact': 'zap'})
    assert r.status_code == 200, r.text
    item = admin.get('/admin/streamers').json()['items'][0]
    assert (item['pix_key_type'], item['destination_masked']) == ('email', '••••om')
    assert 'streamer@exemplo.com' not in admin.get('/admin/streamers').text
    assert admin.get(f"/admin/streamers/{streamer['id']}").json()['pix_key'] == 'streamer@exemplo.com'


def _assert_number_error(response, field):
    assert response.status_code == 422, response.text
    assert 'número' in response.json()['fields'][field], response.text


@pytest.mark.parametrize('value', [-1, 'dez', True, 10.5])
def test_comissao_so_aceita_numero_nao_negativo(admin, value):
    _assert_number_error(admin.post('/admin/streamers', json={**BASE, 'commission_bps': value}), 'commission_bps')


@pytest.mark.parametrize(('field', 'value'), [
    (field, value) for field in ('discount_value', 'max_redemptions', 'per_user_limit') for value in (-1, 'abc', True)])
def test_valores_e_limites_do_cupom(admin, field, value):
    r = admin.post('/admin/coupons', json={'code': 'NUMERO', 'discount_type': 'percent', 'discount_value': 10, field: value})
    _assert_number_error(r, field)


def test_status_do_cupom_aparece_mesmo_desativado(admin):
    streamer = _streamer(admin)
    assert admin.get('/admin/streamers').json()['items'][0]['coupon_state'] is None
    coupon = _coupon(admin, streamer).json()
    assert admin.patch(f"/admin/coupons/{coupon['id']}", json={'active': False}).status_code == 200
    item = admin.get('/admin/streamers').json()['items'][0]
    assert (item['coupon_state'], item['has_active_coupon'], item['coupon_code']) == ('disabled', False, None)


def test_email_usa_o_layout_dos_demais_e_escapa_o_cadastro():
    subject, text, body = streamer_email.message(
        {'name': '<b>Zé & "Cia"</b>', 'commission_bps': 1250, 'destination_masked': '••••om'},
        {'code': 'ZE10', 'discount_type': 'percent', 'discount_value': 10, 'valid_from': None, 'valid_until': None},
        legal.streamer_payout_rule({'payment_gateway': 'mercadopago'}))
    assert '<b>Zé' not in body and '&lt;b&gt;Zé &amp; &quot;Cia&quot;&lt;/b&gt;' in body
    for part in ('max-width:600px', '#22123d', 'color-scheme', '/logo.png', 'TIME DE FORA', 'ZE10', '10% de desconto',
                 '12,5%', 'Como você recebe', '<li', 'final om', 'Algo errado?', 'mailto:suporte@timedefora.com.br',
                 'Termos de uso', 'Abrir o Time de Fora', 'role="presentation"'):
        assert part in body, part
    for part in ('ZE10', '10% de desconto', '12,5%', '24 horas', 'suporte@timedefora.com.br', 'ZIP'):
        assert part in text, part
    assert '<' not in text.replace('<b>Zé & "Cia"</b>', '')


@pytest.mark.parametrize('paid_on', ['2999-01-01', '2026-02-31', '2026-12'])
def test_repasse_recusa_data_futura_ou_inexistente(admin, paid_on):
    streamer = _streamer(admin)
    r = admin.post(f"/admin/streamers/{streamer['id']}/payouts",
                   json={'expected_amount_cents': 100, 'expected_pix_updated_at': streamer['pix_updated_at'], 'paid_on': paid_on, 'idempotency_key': 'data-invalida-1'})
    assert (r.status_code, r.json()['code']) == (422, 'validation_error'), r.text
