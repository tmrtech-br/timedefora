"""Testes unitários dos formatadores de apresentação no terminal (sem console e sem rede)."""
import logging
import sys

from consoleagent import console_ui, telemetry


def test_format_stage_known_and_unknown():
    assert 'Procurando' in console_ui.format_stage('procurando console')
    assert 'repouso' in console_ui.format_stage('acordando console')
    assert 'Conectando' in console_ui.format_stage('conectando tentativa 1')
    assert 'imagem' in console_ui.format_stage('aguardando primeira imagem')
    assert 'jogo' in console_ui.format_stage('abrindo jogo')
    assert console_ui.format_stage('') == 'Processando etapa...'
    assert console_ui.format_stage('etapa customizada\ndetalhe') == 'etapa customizada...'


def test_format_connection_state_messages():
    assert 'Tudo pronto' in console_ui.format_connection_state('online')
    assert 'reconectar automaticamente' in console_ui.format_connection_state('reconnecting')
    in_use = console_ui.format_connection_state('in_use')
    assert 'Jogador conectado' in in_use
    assert 'Não feche' in in_use


def test_format_error_with_next_steps():
    assert 'config.json' in console_ui.format_error('API inacessível (ConnectError)')
    assert 'ViGEmBus' in console_ui.format_error('vgamepad indisponível')
    assert 'IP' in console_ui.format_error('Console não respondeu')
    assert 'Rotacionar tokens' in console_ui.format_error('API respondeu 401: token inválido')
    assert 'outra janela' in console_ui.format_error('Errno 10048: address already in use')
    generic = console_ui.format_error('falha desconhecida\nlinha 2')
    assert 'falha desconhecida' in generic
    assert 'agent-tecnico.log' in generic


def test_startup_summary_never_claims_ready_on_failure():
    not_ready_hb = console_ui.format_startup_summary(heartbeat_ok=False)
    assert 'tudo pronto' not in not_ready_hb.lower()
    assert 'LocaPlay' in not_ready_hb

    not_ready_err = console_ui.format_startup_summary(heartbeat_ok=True, error='API inacessível (ConnectError)')
    assert 'tudo pronto' not in not_ready_err.lower()
    assert 'config.json' in not_ready_err

    ready = console_ui.format_startup_summary(heartbeat_ok=True)
    assert 'Tudo pronto' in ready


def test_friendly_console_formatter_hides_traceback_but_file_keeps_it(tmp_path):
    formatter = console_ui.FriendlyConsoleFormatter()
    try:
        raise RuntimeError('erro interno detalhado')
    except RuntimeError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name='consoleagent.server',
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg='Falha ao iniciar o servidor',
        args=(),
        exc_info=exc_info,
    )
    terminal_line = formatter.format(record)
    assert 'Traceback' not in terminal_line
    assert 'RuntimeError' not in terminal_line
    assert '\n' not in terminal_line
    assert '[ERRO]' in terminal_line
    assert 'Falha ao iniciar o servidor' in terminal_line
    assert 'agent-tecnico.log' in terminal_line

    # O handler técnico em arquivo mantém o traceback completo.
    handler = telemetry.configure_technical_file_logging(tmp_path)
    try:
        handler.emit(record)
        handler.flush()
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()

    tech_content = (tmp_path / 'agent-tecnico.log').read_text(encoding='utf-8')
    assert 'Traceback' in tech_content
    assert 'RuntimeError: erro interno detalhado' in tech_content
