"""Card 615: os avisos gerados no código usam o layout padrão dos e-mails transacionais."""
from __future__ import annotations

import datetime as dt
import re

import pytest

from app.core import timeutil
from app.services import notifications, streamer_terms

SITE = 'https://timedefora.com.br'
VARIABLES = {'nome_usuario': 'fulano', 'site': SITE, 'link': SITE + '/streamer', 'aviso': 'Aviso <b>de teste</b>.',
             'versao': '1.5', 'mudanca': '', 'data_vigencia': '29/01/2027 às 10:00', 'codigo': '123456',
             'validade': '10 minutos', 'quando': '30/12/2026 às 09:00', 'tipo': 'Pix', 'destino': '***12'}
CODES = ['payout_delay_changed', 'streamer_access', 'streamer_retention', 'streamer_terms',
         'streamer_terms_scheduled', 'streamer_terms_now', 'payout_destination_confirmation',
         'payout_destination_changed', 'owner_settlement_rejected']


def _render(code, variables=VARIABLES):
    t = notifications._template(None, code, 'email')
    return (notifications.render(t['body_text'], variables, False),
            notifications.render(t['body_html'], variables, True))


@pytest.mark.parametrize('code', CODES)
def test_aviso_usa_o_layout_padrao_sem_url_crua(code):
    text, body = _render(code)
    assert body.startswith('<!doctype html>') and 'color-scheme:light only' in body
    assert '>TDF</td>' in body and 'Mensagem automática da equipe Time de Fora.' in body
    assert '<strong>Olá, fulano!</strong>' in body
    assert text.startswith('Olá, fulano!\n\n') and text.endswith('Equipe Time de Fora')
    assert not re.search(r'\{[a-z_]+\}', text + body) and '<b>de teste' not in body
    # URL só no href do botão, nunca no texto lido.
    assert SITE not in re.sub(r'<[^>]+>', '', body)
    # Um único botão, sem margem: nada sobra antes do rodapé.
    assert body.count('<a href=') == 1 and 'style="margin:0"><tr><td bgcolor="#6525ad"' in body


@pytest.mark.parametrize('code', ['streamer_terms', 'streamer_terms_scheduled', 'streamer_terms_now'])
def test_termos_do_streamer_botao_leva_a_pagina_do_streamer(code):
    text, body = _render(code)
    assert f'href="{SITE}/streamer"' in body and '>Abrir os termos</a>' in body
    assert 'Revisar minha conta' not in body and f'Abrir os termos: {SITE}/streamer' in text


def test_data_de_vigencia_em_destaque():
    text, body = _render('streamer_terms_scheduled')
    assert 'border-left:3px solid #ad76e7' in body
    assert '<strong>Passa a valer em 29/01/2027 às 10:00.</strong>' in body
    assert 'Passa a valer em 29/01/2027 às 10:00.\n' in text and '<' not in text


@pytest.mark.parametrize('scheduled,code', [(True, 'streamer_terms_scheduled'), (False, 'streamer_terms_now')])
def test_publicacao_enfileira_o_modelo_e_as_variaveis(monkeypatch, scheduled, code):
    calls = []
    monkeypatch.setattr(notifications, 'notify', lambda *a, **k: calls.append((a, k)))

    class Conn:
        def execute(self, *a):
            pass

    when = dt.datetime(2027, 1, 29, 13, 0, tzinfo=dt.timezone.utc)
    doc = {'id': 'd', 'version': '1.5', 'announced_at': when, 'published_at': when,
           'scheduled_for': when if scheduled else None}
    streamer_terms._notify(Conn(), doc, 'u', ' Mudou o prazo.')
    (args, kwargs), = calls
    assert args[2] == 'streamer_terms' and kwargs['template'] == code
    variables = {'nome_usuario': 'fulano', 'site': SITE, **args[3]}
    text, body = _render(code, variables)
    assert 'versão 1.5). Mudou o prazo.' in text and timeutil.fmt(when) in body
    assert not re.search(r'\{[a-z_]+\}', text + body)


def test_aviso_no_site_nao_muda():
    t = notifications._template(None, 'streamer_terms_scheduled', 'in_app')
    assert t['body_text'] == 'Olá, {nome_usuario}! {aviso} Veja em {site}/streamer.'
