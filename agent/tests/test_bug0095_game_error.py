"""BUG-0095: erro do próprio jogo passa; telas do PS5 continuam bloqueadas; o log diz o que bloqueou."""
import logging

import pytest

from test_bug0089_cloud_observation import observe  # noqa: F401

R6 = ['Erro de conexão com os servidores Rainbow Six® Siege.',
      'Código de erro Rainbow Six® Siege: [0-0x00000206]',
      'Os servidores Rainbow Six® Siege encontram-se indisponíveis.',
      'Tente novamente mais tarde.',
      'Para esclarecimentos, consulte http://support.ubisoft.com.', 'OK']


@pytest.mark.parametrize('lines', [R6, R6 + ['Uso remoto conectado'], ['Erro', 'OK'],
                                   ['Ocorreu um erro.', 'Tente novamente.', 'OK']])
def test_erro_do_jogo_passa(observe, lines):
    assert observe(lines) is not None


@pytest.mark.parametrize('lines', [
    ['Algo deu errado com este jogo ou aplicativo.', 'OK'],
    ['Ocorreu um erro no seguinte aplicativo:', 'Rainbow Six', 'OK'],
    ['Ocorreu um erro.', 'CE-108255-1', 'OK'],
    ['Código de erro: WS-116329-0', 'OK'],
    ['Não foi possível verificar a licença.', 'OK'],
    ['Erro', 'Fechar aplicativo', 'OK'],
])
def test_erro_do_ps5_continua_bloqueado(observe, lines):
    assert observe(lines) is None


def test_log_informa_a_regra_que_bloqueou(observe, caplog):
    with caplog.at_level(logging.INFO):
        assert observe(['Selecionar usuário']) is None
    assert 'regra=selecionar usuario' in caplog.text


@pytest.mark.parametrize('line', [
    'NW-102216-2', 'WV-109186-0',
    'Algo deu errado com este aplicativo', 'Ocorreu um erro no software do sistema',
])
def test_demais_erros_do_console_bloqueiam(observe, line):
    assert observe([line]) is None
