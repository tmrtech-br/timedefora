"""Testes do mapeamento de códigos de erro de conexão Remote Play (sem rede nem console)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from consoleagent import links  # noqa: E402
from consoleagent.connection_errors import CONNECTION_ERRORS, enrich_message, explain  # noqa: E402


@pytest.mark.parametrize('code_or_text,expected_hex', [
    (0x80108B10, '0x80108B10'),
    ('0x80108B10', '0x80108B10'),
    ('RP-Application-Reason: B10', '0x80108B10'),
    ('Another Remote Play session is connected to host', '0x80108B10'),
    (0x80108B11, '0x80108B11'),
    ('B11', '0x80108B11'),
    ('Remote Play versions do not match on host and client', '0x80108B11'),
    (0x80108B12, '0x80108B12'),
    ('0x80108B12', '0x80108B12'),
    ('80108b12', '0x80108B12'),
    ('Unknown Error type: 2148567826', '0x80108B12'),
    ('RP-Application-Reason: B12', '0x80108B12'),
    (0x80108B13, '0x80108B13'),
    ('RP-Application-Reason: B13', '0x80108B13'),
    ('Remote Play busy on host; previous session not released', '0x80108B13'),
    ('busy', '0x80108B13'),
    ('sessão anterior não liberada', '0x80108B13'),
    (0x80108B15, '0x80108B15'),
    ('RP-Application-Reason: B15', '0x80108B15'),
    ('RP Crashed on Host; Host needs restart', '0x80108B15'),
    (0x80108B26, '0x80108B26'),
    ('0x80108B26', '0x80108B26'),
    ('80108b26', '0x80108B26'),
    ('Unknown Error type: 2148567846', '0x80108B26'),
    ('RP-Application-Reason: B26', '0x80108B26'),
])
def test_explain_codigos_mapeados_em_diferentes_formatos(code_or_text, expected_hex):
    info = explain(code_or_text)
    assert info is not None
    assert set(info) == {'causa', 'acao'}
    assert expected_hex in info['causa']
    assert info['acao']


def test_tabela_cobre_todos_os_codigos_esperados():
    assert set(CONNECTION_ERRORS) == {
        0x80108B10,
        0x80108B11,
        0x80108B12,
        0x80108B13,
        0x80108B15,
        0x80108B26,
    }


@pytest.mark.parametrize('unknown', [
    None,
    '',
    '   ',
    True,
    0x80108B99,
    '0x80108B99',
    '80108b99',
    'RP-Application-Reason: B99',
    'Unknown Error type: 999999',
    'sem detalhes.',
])
def test_explain_codigo_desconhecido_retorna_none_e_preserva_mensagem(unknown):
    assert explain(unknown) is None
    if isinstance(unknown, str):
        assert enrich_message(unknown) == unknown


def test_enrich_message_preserva_codigo_original_e_nao_duplica():
    raw = 'Unknown Error type: 2148567826'
    enriched = enrich_message(raw)
    assert enriched.startswith(raw)
    assert '0x80108B12' in enriched
    assert 'Causa provável:' in enriched
    assert 'Próximo passo:' in enriched
    assert enrich_message(enriched) == enriched


def test_links_explain_refusal_e_raise_refusal_preservam_fluxo():
    with pytest.raises(links.LinkError) as exc_info:
        links._raise_refusal('O console recusou a conexão: ', 'Unknown Error type: 2148567826', 'PS5')
    msg = str(exc_info.value)
    assert 'Unknown Error type: 2148567826' in msg
    assert '0x80108B12' in msg
    assert 'aguarde cerca de 2 minutos' in msg.lower()
    assert not getattr(exc_info.value, 'busy_session', False)

    with pytest.raises(links.LinkError) as busy_info:
        links._raise_refusal(
            'O console recusou a conexão: ',
            'Remote Play busy on host; previous session not released',
            'PS5',
        )
    assert getattr(busy_info.value, 'busy_session', False) is True
    assert 'Remote Play busy on host; previous session not released' in str(busy_info.value)

    assert links._explain_refusal('sem detalhes.', 'PS5') == 'sem detalhes.'
