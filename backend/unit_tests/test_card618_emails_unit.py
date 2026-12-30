"""Card 618: os seis avisos que ainda saíam em HTML simples usam o layout padrão, sem mudar o texto."""
from __future__ import annotations

import re

import pytest

from app.services import notifications

SITE = 'https://timedefora.com.br'
VARIABLES = {'nome_usuario': 'fulano', 'site': SITE, 'link': SITE + '/destino', 'codigo': 'TDF-1234',
             'jogo': 'Jogo <b>Exemplo</b>', 'devolucao': 'O estorno do valor pago já foi solicitado.',
             'aviso': 'Transferência não concluída.', 'data': '28/12/2026', 'vendas': '3', 'enviado': 'R$ 42,00',
             'retido': 'R$ 7,00', 'falhas': '0', 'motivo': ' Motivo: cadastro incompleto.'}
JOGO = ('O console não estava com {jogo}, o jogo da sua reserva {codigo}, e não conseguimos corrigir. '
        'Encerramos a sessão. {devolucao}')
RESUMO = ('Repasse de {data} (Stripe, ambiente de teste): {enviado} em {vendas} venda(s). Retido: {retido}.'
          '{motivo} O repasse por Pix não muda.')
# código: (assunto, texto de antes do card 618, rótulo do botão)
CASES = {
    'wrong_game_ended': ('Sessão encerrada: não conseguimos abrir o seu jogo', 'Olá, {nome_usuario}! ' + JOGO,
                         'Ver a reserva'),
    'stripe_money_alert': ('Atenção: transferência no Stripe', 'Stripe (ambiente de teste), {codigo}: {aviso}',
                           'Ver repasses'),
    'stripe_batch_report': (
        'Relatório semanal do repasse',
        'Lote de {data} (Stripe, ambiente de teste) fechado: {vendas} venda(s), {enviado} enviados, '
        '{retido} retidos, {falhas} falha(s). O relatório está em Repasses.', 'Ver repasses'),
    'stripe_payout_summary': ('Seu repasse semanal', 'Olá, {nome_usuario}! ' + RESUMO, 'Ver meu cadastro'),
    'multiplayer_resolution': (
        'Reserva multiplayer indisponível',
        'A conta do segundo jogador da reserva {codigo} está indisponível. '
        'Se houver pagamento, solicite o estorno integral ou procure a equipe de suporte.', 'Ver minhas sessões'),
    'refund_resolution': (
        'Reembolso da reserva em análise',
        'O reembolso da reserva {codigo} está em análise. Entre em contato com o suporte para resolver sua reserva.',
        'Falar com o suporte'),
}


def _plain(fragment: str) -> str:
    return ' '.join(re.sub(r'<[^>]+>', ' ', fragment).split())


@pytest.mark.parametrize('code', CASES)
def test_aviso_usa_o_layout_padrao_sem_mudar_o_texto(code):
    subject, old_text, label = CASES[code]
    t = notifications._template(None, code, 'email')
    text = notifications.render(t['body_text'], VARIABLES, False)
    body = notifications.render(t['body_html'], VARIABLES, True)

    assert t['subject'] == subject and t['body_text'] == old_text
    assert body.startswith('<!doctype html>') and 'color-scheme:light only' in body
    assert '>TDF</td>' in body and 'Mensagem automática da equipe Time de Fora.' in body
    assert '<strong>Olá, fulano!</strong>' in body
    assert not re.search(r'\{[a-z_]+\}', text + body) and '<b>Exemplo' not in body
    # Um único botão, para o mesmo destino de antes, sem URL crua no corpo.
    assert body.count('<a href=') == 1 and f'<a href="{SITE}/destino"' in body and f'>{label}</a>' in body
    assert SITE not in _plain(body)
    # O texto do aviso continua inteiro e na mesma ordem (só dividido em parágrafos).
    notice = notifications.render(old_text, VARIABLES, True).removeprefix('Olá, fulano! ')
    paragraphs = re.findall(r'<p style="margin:0 0 16px">(.*?)</p>', body)
    assert ' '.join(' '.join(paragraphs).split()) == ' '.join(notice.split())


@pytest.mark.parametrize('code', CASES)
def test_aviso_no_site_nao_muda(code):
    subject, old_text, _ = CASES[code]
    t = notifications._template(None, code, 'in_app')
    assert (t['subject'], t['body_text']) == (subject, old_text)
