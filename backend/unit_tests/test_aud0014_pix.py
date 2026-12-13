"""Testes unitários da validação e normalização de chave PIX (AUD-0014)."""
import pytest

from app.routers.owner import _pix_key_ok


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        # CPF com e sem pontuação
        ('12345678909', '12345678909'),
        ('123.456.789-09', '12345678909'),
        ('  123.456.789-09  ', '12345678909'),
        # CNPJ com e sem pontuação
        ('11222333000181', '11222333000181'),
        ('11.222.333/0001-81', '11222333000181'),
        # E-mail válido (normalizado para minúsculo)
        ('Usuario@Exemplo.COM.BR', 'usuario@exemplo.com.br'),
        ('dono.console+pix@sub.dominio.org', 'dono.console+pix@sub.dominio.org'),
        # Telefone (+55 e 10-11 dígitos)
        ('+5511999998888', '+5511999998888'),
        ('+55 (11) 99999-8888', '+5511999998888'),
        ('+55 85 3333-4444', '+558533334444'),
        # Chave aleatória (UUID 36 caracteres)
        ('550e8400-e29b-41d4-a716-446655440000', '550e8400-e29b-41d4-a716-446655440000'),
        ('550E8400-E29B-41D4-A716-446655440000', '550e8400-e29b-41d4-a716-446655440000'),
    ],
)
def test_pix_key_ok_valid(raw: str, expected: str):
    assert _pix_key_ok(raw) == expected


@pytest.mark.parametrize(
    'raw',
    [
        None,
        '',
        '   ',
        'abcde',
        'qualquer-coisa',
        '12345',
        '1234567890',  # 10 dígitos sem +55
        '123456789012',  # 12 dígitos
        '12345678901',  # CPF com dígitos verificadores inválidos
        '123.456.789-01',
        '12345678000199',  # CNPJ com dígitos verificadores inválidos
        '12.345.678/0001-99',
        '11111111111',  # CPF com dígitos repetidos
        '11111111111111',  # CNPJ com dígitos repetidos
        '11999998888',  # telefone sem +55 não pode passar como CPF
        '123.456.789-01a',
        '---12345678901---',
        'sem-arroba.com',
        'usuario@dominio',
        'usuario@.com',
        'usuario@dominio..com',
        '@dominio.com',
        'usuario@dominio.c',
        'com espaco@dominio.com',
        '+111999998888',  # DDI diferente de +55
        '+551199999',  # menos de 10 dígitos
        '+55119999988887',  # mais de 11 dígitos
        '+55abc1199999888',
        '550e8400-e29b-41d4-a716-44665544000',  # UUID curto (35 chars)
        '550e8400-e29b-41d4-a716-44665544000g',  # UUID com char não hex
    ],
)
def test_pix_key_ok_invalid(raw: str | None):
    assert _pix_key_ok(raw) is None
