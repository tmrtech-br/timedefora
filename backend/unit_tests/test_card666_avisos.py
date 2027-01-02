"""Card 666 pacote 2: parâmetros desligados, textos dos avisos e data do e-mail, sem banco."""
from datetime import date, datetime, timezone

import pytest

from app.services import notifications, settings_store
from app.services import streamer_partnership as partnership
from app.services import streamer_partnership_notices as notices


def _at(day, hour=15, month=1, year=2027):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


def test_avisos_e_pedido_de_saida_nascem_desligados():
    assert settings_store.DEFAULTS['streamer_partnership_notices_enabled'] is False
    assert settings_store.DEFAULTS['streamer_exit_request_enabled'] is False


@pytest.mark.parametrize('stored,expected', [
    ({}, (False, False)),
    ({'streamer_exit_request_enabled': True}, (False, False)),          # saída depende dos avisos
    ({'streamer_partnership_notices_enabled': True}, (True, False)),
    ({'streamer_partnership_notices_enabled': True, 'streamer_exit_request_enabled': True}, (True, True)),
    ({'streamer_partnership_notices_enabled': 'true'}, (False, False)),  # só o booleano liga
])
def test_parametros_efetivos(stored, expected):
    assert notices.flags(stored) == expected


@pytest.mark.parametrize('code', [notices.PAUSED, notices.PAUSE_ENDING, notices.RESUMED, notices.END_NOTICE,
                                  notices.EXIT_NOTICE, notices.CANCELLED, notices.ENDED_NOW, notices.ENDED,
                                  notices.DATE_SET, notices.STAFF_PAUSE_ENDING, notices.STAFF_RETURN_HELD])
def test_todo_aviso_tem_texto_para_portal_e_email(code):
    for channel in ('email', 'in_app'):
        template = notifications._template(None, code, channel)
        assert template['subject'] and template['body_text'] and template['body_html']


def test_texto_do_motivo_sai_escapado_no_email():
    template = notifications._template(None, notices.PAUSED, 'email')
    body = notifications.render(template['body_html'], {'motivo': '<script>x</script>', 'nome_usuario': 'a',
                                                        'data': '01/02/2027', 'cupom': 'DEMO10',
                                                        'link': 'https://exemplo.test'}, True)
    assert '<script>' not in body and '&lt;script&gt;' in body


def test_data_do_email_conta_do_envio_e_nunca_antes_do_portal():
    payload = {'data': 'antiga', 'motivo': 'x'}
    row = {'portal_notice_at': _at(11)}
    assert notices.dated(payload, row, _at(11))['data'] == '20/01/2027'
    assert notices.dated(payload, row, _at(13))['data'] == '22/01/2027'     # e-mail saiu depois
    assert notices.dated(payload, {'portal_notice_at': _at(13)}, _at(11))['data'] == '22/01/2027'
    assert payload['data'] == 'antiga'
    assert notices.dated(payload, {'portal_notice_at': None}, _at(11))['data'] == 'a definir'


@pytest.mark.parametrize('delivery,expected', [
    ({'status': 'failed', 'attempts': 5, 'max_attempts': 5, 'sent_at': None, 'provider_message_id': None}, True),
    ({'status': 'failed', 'attempts': 2, 'max_attempts': 5, 'sent_at': None, 'provider_message_id': None}, False),
    ({'status': 'failed', 'attempts': 5, 'max_attempts': 5, 'sent_at': None, 'provider_message_id': 'aceito'}, False),
    ({'status': 'skipped', 'attempts': 0, 'max_attempts': 5, 'sent_at': None, 'provider_message_id': None}, True),
    ({'status': 'pending', 'attempts': 0, 'max_attempts': 5, 'sent_at': None, 'provider_message_id': None}, False),
    (None, True),
])
def test_reenvia_so_o_email_que_desistiu(delivery, expected):
    assert notices.gave_up(delivery) is expected


def test_data_do_pedido_do_streamer_conta_do_proprio_pedido():
    assert partnership.business_deadline(_at(11), partnership.NOTICE_BUSINESS_DAYS) == date(2027, 1, 20)


@pytest.mark.parametrize('send', ['return_held', '_pause_ending_staff'])
def test_alerta_interno_da_equipe_vai_tambem_por_email(monkeypatch, send):
    queued = []
    monkeypatch.setattr(notices, 'all_', lambda *a: [{'id': 'super'}])
    monkeypatch.setattr(notifications, 'notify', lambda *a, **k: queued.append((a, k)))
    if send == 'return_held':
        notices.return_held(None, {'id': 's', 'name': 'Fulana'})
    else:
        notices.pause_ending_staff(None, {'id': 's', 'name': 'Fulana'}, _at(11), 'chave')
    assert queued[0][1].get('email', True) is True
    assert queued[0][0][2] in notifications.ESSENTIAL_EMAIL


@pytest.mark.parametrize('status,expected', [('paused', 'segue pausado'), ('active', 'continua ativo')])
def test_situacao_do_cupom_segue_o_cadastro(status, expected):
    assert notices.coupon_state(status) == expected


def test_sem_conta_vinculada_o_aviso_nao_promete_prazo():
    text = notifications._template(None, notices.END_NOTICE_UNLINKED, 'email')['body_text']
    assert '{data}' not in text and 'contados deste e-mail' not in text


def test_falha_na_varredura_de_avisos_nao_para_o_job(monkeypatch):
    from contextlib import nullcontext

    def broken(limit):
        raise RuntimeError('banco')

    monkeypatch.setattr(notices, 'sweep', broken)
    monkeypatch.setattr(partnership, 'tx', lambda *a: nullcontext())
    monkeypatch.setattr(partnership, 'all_', lambda *a: [])
    assert partnership.run() == 0
