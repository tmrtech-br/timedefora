"""Testes de layout e UI do Painel Time de Fora com navegador real (Playwright)."""
from __future__ import annotations

import threading
import pytest

from painel import banco, server, services


@pytest.fixture()
def painel_ui(monkeypatch, tmp_path):
    state = {
        'em': '12:00:00',
        'resumo': {'nivel': 'ok', 'texto': 'Tudo funcionando.'},
        'servicos': [
            {
                'id': 'agente',
                'nome': 'Agente dos consoles',
                'uso': 'Conversa com os consoles e leva imagem e controle ao jogador.',
                'estado': 'rodando',
                'detalhe': 'Respondendo normalmente.',
                'pids': [100],
                'cpu_pct': 3.2,
                'ram_mb': 110.0,
                'uptime_s': 600,
                'historico': {'ultimo': None, 'recentes': 0, 'instavel': False},
            },
            {
                'id': 'api',
                'nome': 'API do site',
                'uso': 'Reservas, contas e pagamentos do site.',
                'estado': 'rodando',
                'detalhe': 'Respondendo normalmente.',
                'pids': [101],
                'cpu_pct': 2.1,
                'ram_mb': 140.0,
                'uptime_s': 600,
                'historico': {'ultimo': None, 'recentes': 0, 'instavel': False},
            },
            {
                'id': 'tunel',
                'nome': 'Túnel de acesso',
                'uso': 'Liga o site na internet a este computador.',
                'estado': 'rodando',
                'detalhe': 'Conectado à Cloudflare (4 conexões registradas).',
                'pids': [102],
                'cpu_pct': 0.5,
                'ram_mb': 35.0,
                'uptime_s': 600,
                'historico': {'ultimo': None, 'recentes': 0, 'instavel': False},
            },
        ],
        'sessao': {
            'ativa': True,
            'em_sessao': 2,
            'total_vinculados': 3,
            'ultima_medicao_s': 1,
            'consoles': [
                {
                    'nome': 'PS5-481',
                    'console_id': 'c-1',
                    'cadastrado': True,
                    'estado': 'sessao',
                    'alerta': False,
                    'idade_s': 1,
                    'jogador': 'PlayerAlpha',
                    'dados': {
                        'fps_enviado': 60.0,
                        'fps_recebido': 59.9,
                        'bitrate_efetivo_bps': 4000000,
                        'bitrate_alvo_bps': 4500000,
                        'rede_perda_max_pct': 0.0,
                        'rede_rtt_ms': 14.2,
                        'resolucao': [1280, 720],
                        'codec': 'video/H264',
                        'aparelho': 'desktop',
                        'jogador': 'PlayerAlpha',
                    },
                },
                {
                    'nome': 'PS5-Sala-Principal-Edicao-Especial-Nome-Muito-Longo-Para-Validar-Quebra-De-Linha',
                    'console_id': 'c-2',
                    'cadastrado': True,
                    'estado': 'sessao',
                    'alerta': False,
                    'idade_s': 2,
                    'jogador': 'Jogador_Com_Nome_Muito_Longo_24chars_Extra',
                    'dados': {
                        'fps_enviado': 30.0,
                        'bitrate_efetivo_bps': 2500000,
                        'rede_perda_max_pct': 0.0,
                        'rede_rtt_ms': 22.0,
                        'resolucao': [1280, 720],
                        'codec': 'video/H264',
                        'aparelho': 'ios',
                        'jogador': 'Jogador_Com_Nome_Muito_Longo_24chars_Extra',
                    },
                },
                {
                    'nome': 'PS5-Sem-Nome',
                    'console_id': 'c-3',
                    'cadastrado': True,
                    'estado': 'sessao',
                    'alerta': False,
                    'idade_s': 3,
                    'jogador': None,
                    'dados': {
                        'fps_enviado': 30.0,
                        'bitrate_efetivo_bps': 2000000,
                        'rede_perda_max_pct': 0.0,
                        'rede_rtt_ms': 18.0,
                        'resolucao': [1280, 720],
                        'codec': 'video/H264',
                        'aparelho': 'android',
                    },
                },
                {
                    'nome': 'PS4-Reserva',
                    'console_id': None,
                    'cadastrado': True,
                    'estado': 'livre',
                    'alerta': False,
                    'idade_s': None,
                    'jogador': None,
                    'dados': None,
                },
            ],
            'sessoes': [{'id': 'c-1', 'nome': 'PS5-481'}, {'id': 'c-2', 'nome': 'PS5-Longo'}],
        },
        'sistema': {'cpu_pct': 24.0, 'ram_pct': 48.0, 'ram_usada_gb': 15.4, 'ram_total_gb': 32.0},
    }
    log_dir = tmp_path / 'logs'
    log_dir.mkdir()
    long_line = '12:00:00 [INFO] ' + ('A' * 260)
    (log_dir / 'agent-20261212-000000.log').write_text(
        '\n'.join([long_line, '12:00:01 [AVISO] aviso teste', '12:00:02 [ERRO] erro teste'] * 20) + '\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services, 'LOGS_DIR', log_dir)
    monkeypatch.setattr(services, 'snapshot', lambda: state)
    monkeypatch.setattr(
        banco,
        'consultar',
        lambda: {
            'ok': True,
            'em_uso': 6,
            'minutos_padrao': 10,
            'por_estado': [
                {'estado': 'idle', 'sessoes': 4, 'mais_antiga_s': 180},
                {'estado': 'active', 'sessoes': 2, 'mais_antiga_s': 12},
            ],
        },
    )
    srv = server.PainelServer(0, token='tok-ui')
    thread = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield srv, state
    srv.shutdown()
    srv.server_close()


def test_painel_visao_geral_e_console_sem_overflow_e_com_jogador(painel_ui):
    sync_playwright = pytest.importorskip('playwright.sync_api').sync_playwright
    srv, state = painel_ui
    url = f'http://127.0.0.1:{srv.port}/?t={srv.token}'

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for width, height in ((1440, 900), (1366, 768), (1280, 720), (390, 844)):
                page = browser.new_page(viewport={'width': width, 'height': height})
                page.goto(url, wait_until='networkidle')
                page.wait_for_selector('.svc')
                page.click('#btn-banco-ver')
                page.wait_for_selector('#banco-lista:not([hidden])')

                # 1) Conexões do banco legível e traduzido
                banco_txt = page.inner_text('#banco-lista')
                assert 'Ociosas' in banco_txt and 'Ativas' in banco_txt
                assert '6/15 em uso' in page.inner_text('#banco-tag')

                # 2) Card Registro contido sem overflow e sem colidir com rodapé
                layout = page.evaluate("""() => {
                    const vista = document.querySelector('#vista-geral').getBoundingClientRect();
                    const logs = document.querySelector('.logs').getBoundingClientRect();
                    const logview = document.querySelector('.logview').getBoundingClientRect();
                    const foot = document.querySelector('.foot').getBoundingClientRect();
                    const shell = document.querySelector('.shell').getBoundingClientRect();
                    return {
                        docOverflowX: document.documentElement.scrollWidth > window.innerWidth,
                        vistaBottom: vista.bottom,
                        logsBottom: logs.bottom,
                        logviewBottom: logview.bottom,
                        logviewRight: logview.right,
                        logsRight: logs.right,
                        shellBottom: shell.bottom,
                        footTop: foot.top,
                        desktop: window.innerWidth > 900,
                        tallDesktop: window.innerHeight >= 768 && window.innerWidth > 900,
                    };
                }""")
                assert not layout['docOverflowX'], f'Overflow horizontal em {width}x{height}: {layout}'
                assert layout['logviewBottom'] <= layout['logsBottom'] + 1, layout
                assert layout['logviewRight'] <= layout['logsRight'] + 1, layout
                assert layout['logsBottom'] <= layout['vistaBottom'] + 1, layout
                if layout['desktop']:
                    assert layout['shellBottom'] <= layout['footTop'] + 1, layout
                if layout['tallDesktop']:
                    assert layout['logsBottom'] <= layout['shellBottom'] + 1, layout
                    assert layout['logsBottom'] <= layout['footTop'] + 1, layout

                # 3) Menu Consoles: com jogador, nome longo e sem jogador
                page.click('.nav-item[data-v="consoles"]')
                page.click('#combo-in')
                page.click('#combo-lista li[data-nome="PS5-481"]')
                jogador_text = page.inner_text('.cview > .jogador')
                assert 'PlayerAlpha' in jogador_text
                assert 'Computador' in jogador_text

                # Nome longo (console + jogador) não estoura largura
                long_console = 'PS5-Sala-Principal-Edicao-Especial-Nome-Muito-Longo-Para-Validar-Quebra-De-Linha'
                page.click('#combo-in')
                page.click(f'#combo-lista li[data-nome="{long_console}"]')
                long_text = page.inner_text('.cview > .jogador')
                assert 'Jogador_Com_Nome_Muito_Longo_24chars_Extra' in long_text
                long_metrics = page.evaluate("""() => {
                    const card = document.querySelector('.cview > .jogador .grupo').getBoundingClientRect();
                    const dd = document.querySelector('.cview > .jogador .grupo dd').getBoundingClientRect();
                    return {
                        docOverflowX: document.documentElement.scrollWidth > window.innerWidth,
                        ddInsideCard: dd.right <= card.right + 1,
                    };
                }""")
                assert not long_metrics['docOverflowX'], long_metrics
                assert long_metrics['ddInsideCard'], long_metrics

                # Console sem jogador / sem sessão
                page.click('#combo-in')
                page.click('#combo-lista li[data-nome="PS4-Reserva"]')
                assert 'não está em sessão agora' in page.inner_text('#cdetalhe')
                assert page.locator('.cview > .jogador').count() == 0

                # Console em sessão sem username retornado do backend -> fallback "—"
                page.click('#combo-in')
                page.click('#combo-lista li[data-nome="PS5-Sem-Nome"]')
                fallback_text = page.inner_text('.cview > .jogador')
                assert '—' in fallback_text and 'Android' in fallback_text
                page.close()
        finally:
            browser.close()
