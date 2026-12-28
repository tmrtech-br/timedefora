import pytest

from app.core.money import scrub_audit_row, scrub_support_money


@pytest.mark.parametrize('text', [
    '30reais', '1 real', '30 R$', '30,00R$', 'R$30mil', 'R$ 50k',
    'R$ 30por hora', 'R$: 30', 'RS$ 30', 'BRL 30', 'R$1,234.56',
    'R$ 1500.00', 'R$30,00reais', 'R$ 30.50', '30.50', '30,00', '30,00,',
])
def test_variantes_monetarias(text):
    masked = scrub_support_money(text)
    assert masked.startswith('•••')
    assert not any(c.isdigit() for c in masked)


@pytest.mark.parametrize('text', [
    'fps 59,94', 'ping 1,50 ms', 'versão 10,15', 'PS4 2,00 GB',
    'rs2000', 'rs 2 vezes', '99,99% de perda', '3,14', 'rs10@mail.com',
])
def test_contexto_tecnico_e_identificadores_preservados(text):
    assert scrub_support_money(text) == text


def test_identificadores_estruturados_nao_sao_mascarados():
    assert scrub_support_money({'username': 'RS2000', 'email': 'RS10@mail.com', 'author': 'RS2024'}) == {
        'username': 'RS2000', 'email': 'RS10@mail.com', 'author': 'RS2024'}


def test_auditoria_do_chamado_mascara_assunto():
    row = scrub_audit_row({'table_name': 'support_tickets', 'new_data': {'subject': 'Valor 30 reais'}})
    assert row['new_data']['subject'] == 'Valor \u2022\u2022\u2022'
