"""O registro pode ficar gravado em disco: não deve guardar o endereço do aparelho do jogador."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_bibliotecas_que_registram_enderecos_ficam_em_aviso():
    from consoleagent.__main__ import configure_logging

    configure_logging()
    for name in ('aioice', 'aioice.ice', 'httpx'):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO), name
    assert logging.getLogger('aioice.ice').isEnabledFor(logging.WARNING)
    assert logging.getLogger('consoleagent').getEffectiveLevel() <= logging.INFO or logging.getLogger().level > logging.INFO


def test_avisos_com_endereco_sao_mascarados():
    from consoleagent.__main__ import MaskAddresses

    record = logging.LogRecord('aioice.ice', logging.WARNING, __file__, 1, 'falha em %s e %s; local %s',
                               ('203.0.113.77', '2001:db8:85a3::8a2e:370:7334', '127.0.0.1'), None)
    assert MaskAddresses().filter(record)
    text = record.getMessage()
    assert '203.0.113.77' not in text and '2001:db8' not in text
    assert '127.0.0.1' in text
    clock = logging.LogRecord('x', logging.INFO, __file__, 1, 'às 06:39:31, quadro 65535, versão 0.2.0', (), None)
    MaskAddresses().filter(clock)
    assert clock.getMessage() == 'às 06:39:31, quadro 65535, versão 0.2.0'
