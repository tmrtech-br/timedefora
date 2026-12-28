import pytest

from app.core.money import scrub_audit_row, scrub_support_money


@pytest.mark.parametrize('text', [
    '30reais', '1 real', '30 R$', '30,00R$', 'R$30mil', 'R$ 50k',
    'R$ 30por hora', 'R$: 30', 'RS$ 30', 'BRL 30', 'R$1,234.56',
    'R$ 1500.00', 'R$30,00reais', 'R$ 30.50', '30.50', '30,00', '30,00,',
    'R$30', 'RS30', 'BRL30', 'R$30reais', '30 real', 'R$:30', '30,00reais',
])
def test_variantes_monetarias(text):
    masked = scrub_support_money(text)
    assert masked.startswith('•••')
    assert not any(c.isdigit() for c in masked)
    row = scrub_audit_row({'table_name': 'support_tickets', 'new_data': {'subject': text}})
    assert row['new_data']['subject'] == masked


@pytest.mark.parametrize('text', [
    'fps 59,94', 'ping 1,50 ms', 'versão 10,15', 'PS4 2,00 GB',
    'rs2000', 'rs2024', 'rs 2 vezes', '99,99% de perda', '3,14', 'rs10@mail.com',
    '28/12/2026', '28.12.2026', '2026-12-28T15:30:00Z', 'LP-ABC234',
    'v1.20.3', '192.168.1.100', '550e8400-e29b-41d4-a716-446655440000',
])
def test_contexto_tecnico_e_identificadores_preservados(text):
    assert scrub_support_money(text) == text


def test_identificadores_estruturados_nao_sao_mascarados():
    assert scrub_support_money({'username': 'RS2000', 'email': 'RS10@mail.com', 'author': 'RS2024'}) == {
        'username': 'RS2000', 'email': 'RS10@mail.com', 'author': 'RS2024'}


def test_auditoria_do_chamado_mascara_assunto():
    row = scrub_audit_row({'table_name': 'support_tickets', 'new_data': {'subject': 'Valor 30 reais'}})
    assert row['new_data']['subject'] == 'Valor \u2022\u2022\u2022'


@pytest.mark.parametrize('text', [
    '5,00', '9,90', 'cobrou 9,90 ontem', 'cobrou 5,27', '2,50', '0,50', 'valor 8,00',
    '1.234,56', '1.500,00', '1.234,00', '12.345,00', 'paguei 1.234,56',
    'R $ 30', 'R $30', 'rs30', 'rs 30', 'Rs 30', 'Rs30',
    'valor.R$30', 'Total,R$ 50', '...R$ 30', 'paguei,R$30', 'foi.R$ 30',
    'total...R$ 50', 'ok,30 reais', 'PS5 50,00', 'o PS4 89,90',
    '5 mil reais', 'US$ 30', '$ 30',
])
def test_delta_valores_e_auditoria(text):
    masked = scrub_support_money(text)
    assert '\u2022\u2022\u2022' in masked
    assert not any(c.isdigit() for c in masked.replace('PS4', '').replace('PS5', ''))
    audit = scrub_audit_row({'table_name': 'support_tickets', 'old_data': {'subject': text},
                             'new_data': {'subject': text}, 'details': {'subject': text}, 'reason': text})
    assert all('\u2022\u2022\u2022' in audit[field]['subject'] for field in ('old_data', 'new_data', 'details'))
    assert '\u2022\u2022\u2022' in audit['reason']


@pytest.mark.parametrize('text', [
    'tentei 2 realizar login', 'vi 3 realmente', '2 realidades', '3 realizações',
    'às 14.30', 'dia 28.12', 'dia 25.12', 'firmware 11.02', 'firmware 12.00',
    'iOS 17.40', 'build 10.15', 'bitrate 12.50 Mbps', '15,75 Mbps', '59.94 hz',
    'porta RS-232', 'RS 2024', 'RS 90000-000', '5,27',
])
def test_delta_preserva_contexto(text):
    assert scrub_support_money(text) == text


@pytest.mark.parametrize(('text', 'expected'), [
    ('reserva 1234 R$ 50', 'reserva 1234 \u2022\u2022\u2022'),
    ('paguei 2 R$ 30', 'paguei 2 \u2022\u2022\u2022'),
    ('2 horas 1 R$ 30', '2 horas 1 \u2022\u2022\u2022'),
    ('ps plus 12 R$ 80', 'ps plus 12 \u2022\u2022\u2022'),
    ('dia 5 R$30', 'dia 5 \u2022\u2022\u2022'),
    ('chamado #77 R$30', 'chamado #77 \u2022\u2022\u2022'),
    ('2\nR$ 30', '2\n\u2022\u2022\u2022'),
    ('30 R$ 40', '30 \u2022\u2022\u2022'),
    ('plano 2 r$ 30,00', 'plano 2 \u2022\u2022\u2022'),
    ('rs 1.500', '\u2022\u2022\u2022'),
    ('rs 2.500 ontem', '\u2022\u2022\u2022 ontem'),
    ('rs 1.500,00', '\u2022\u2022\u2022'),
    ('RS 1.500,00', '\u2022\u2022\u2022'),
    ('RS 1.234,56', '\u2022\u2022\u2022'),
    ('Rs1.200', '\u2022\u2022\u2022'),
    ('rs: 1.200,50', '\u2022\u2022\u2022'),
    ('rs 1,500.00', '\u2022\u2022\u2022'),
    ('rs 30,500', '\u2022\u2022\u2022'),
])
def test_delta_valores_com_prefixo_apos_numero_e_rs_milhar(text, expected):
    assert scrub_support_money(text) == expected
    audit = scrub_audit_row({'table_name': 'support_tickets', 'new_data': {'subject': text}})
    assert audit['new_data']['subject'] == expected


@pytest.mark.parametrize(('text', 'expected'), [
    ('valorR$ 30', 'valor\u2022\u2022\u2022'), ('deR$30', 'de\u2022\u2022\u2022'),
    ('éR$ 30', 'é\u2022\u2022\u2022'), ('PIX_R$30', 'PIX_\u2022\u2022\u2022'),
    ('valor: 5,27', 'valor: \u2022\u2022\u2022'), ('valor é 5,27', 'valor é \u2022\u2022\u2022'),
    ('cobrou: 9,99', 'cobrou: \u2022\u2022\u2022'),
    ('firmware: 12.00', 'firmware: 12.00'), ('iOS: 17.40', 'iOS: 17.40'),
    ('2,40 GHz', '2,40 GHz'), ('5,00 GHz', '5,00 GHz'), ('kkk rs 1 vez', 'kkk rs 1 vez'),
])
def test_delta_casos_adicionais(text, expected):
    assert scrub_support_money(text) == expected


@pytest.mark.parametrize('text', [
    'Meu jogo Gears 5 travou', 'Warriors 3', 'Star Wars 2', 'players 2',
    'gamers 10', 'controllers 2', 'errors: 3', 'workers 4', 'Drivers 10.2',
    'no PS4 real', 'testei no PS5 real', 'FIFA23 reais',
])
def test_delta3_preserva_palavras_e_contexto(text):
    assert scrub_support_money(text) == text
    audit = scrub_audit_row({'table_name': 'support_tickets', 'new_data': {'subject': text}})
    assert audit['new_data']['subject'] == text


@pytest.mark.parametrize(('text', 'expected'), [
    ('PS5R$ 300', 'PS5\u2022\u2022\u2022'), ('PS4R$50', 'PS4\u2022\u2022\u2022'),
    ('por2R$30', 'por2\u2022\u2022\u2022'), ('1R$30', '1\u2022\u2022\u2022'),
    ('rs30,00-', '\u2022\u2022\u2022-'), ('rs50,00-ok', '\u2022\u2022\u2022-ok'),
    ('rs 5,27-', '\u2022\u2022\u2022-'),
])
def test_delta3_valores_com_sinais_e_numeros_anteriores(text, expected):
    assert scrub_support_money(text) == expected
