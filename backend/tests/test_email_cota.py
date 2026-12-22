"""Cota diária da Brevo (300/dia): aviso ao passar de 240, no máximo um a cada 24 h."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core import timeutil
from app.core.db import insert, tx
from app.services import email_quota, notifications
from app.services.email_provider import EmailSendError

from conftest import make_user


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    send = lambda to, subject, text, html, **kw: sent.append((to, subject))
    monkeypatch.setattr(settings, 'email_provider', 'smtp')
    monkeypatch.setattr(settings, 'alert_email', 'alerta@exemplo.com')
    monkeypatch.setattr(email_quota, 'send_email', send)
    monkeypatch.setattr(notifications, 'send_email', send)
    monkeypatch.setattr(notifications, '_template', lambda conn, code, channel: {'subject': 's', 'body_text': 't', 'body_html': ''})
    return sent


def _deliveries(user, n, prefix, **extra):
    with tx() as conn:
        for i in range(n):
            insert(conn, 'notification_deliveries', {
                'user_id': user['id'], 'channel': 'email', 'event_code': 'test', 'template_code': 'test',
                'dedupe_key': f'{prefix}:{i}', 'to_address': 'a@exemplo.com', 'payload': Jsonb({}),
                'next_attempt_at': timeutil.now(), **extra})


def _sent(user, n, prefix, ago=timedelta(hours=1)):
    _deliveries(user, n, prefix, status='sent', sent_at=timeutil.now() - ago)


def _alerts(outbox):
    return [to for to, subject in outbox if 'Brevo' in subject]


def test_avisa_ao_passar_de_240_uma_vez_por_24h(outbox):
    user = make_user('cota')
    _sent(user, 239, 'antes')
    _deliveries(user, 1, 'no-limiar')
    notifications.process_deliveries()
    assert _alerts(outbox) == []                      # 240 = 80%, ainda não passou
    _deliveries(user, 1, 'passou')
    notifications.process_deliveries()
    assert _alerts(outbox) == ['alerta@exemplo.com']  # 241
    _deliveries(user, 1, 'depois')
    notifications.process_deliveries()
    assert len(_alerts(outbox)) == 1
    timeutil.set_now(timeutil.now() + timedelta(hours=25))
    _sent(user, 241, 'outro-dia')
    email_quota.alert_if_needed()
    assert len(_alerts(outbox)) == 2


def test_envios_com_mais_de_24h_nao_contam(outbox):
    user = make_user('antigo')
    _sent(user, 250, 'velho', ago=timedelta(hours=25))
    email_quota.alert_if_needed()
    assert outbox == []


def test_falha_no_aviso_permite_nova_tentativa(outbox, monkeypatch):
    user = make_user('falha_aviso')
    _sent(user, 241, 'cheio')

    def boom(*a, **kw):
        raise OSError('fora')
    with monkeypatch.context() as m:
        m.setattr(email_quota, 'send_email', boom)
        email_quota.alert_if_needed()                 # não propaga
    timeutil.set_now(timeutil.now() + timedelta(hours=1))
    email_quota.alert_if_needed()
    assert _alerts(outbox) == ['alerta@exemplo.com']


def test_sem_alert_email_vai_para_o_superadmin(outbox, monkeypatch):
    monkeypatch.setattr(settings, 'alert_email', '')
    boss = make_user('dono_cota', roles=('superadmin',))
    _sent(boss, 241, 'cheio')
    email_quota.alert_if_needed()
    assert _alerts(outbox) == [boss['email']]


def _linha(chave):
    with tx() as conn:
        return conn.execute('select status, attempts, next_attempt_at, last_error from notification_deliveries '
                            'where dedupe_key=%s', (chave,)).fetchone()


def _recusa_smtp(monkeypatch, code, recipient=False):
    def recusa(*a, **kw):
        raise EmailSendError(f'SMTP: SMTPDataError {code}', smtp_code=code, recipient_refused=recipient)
    monkeypatch.setattr(notifications, 'send_email', recusa)


@pytest.mark.parametrize('ja_enviados,code', [(300, 554), (0, 421)])
def test_recusa_por_cota_fica_na_fila_e_nao_gasta_tentativa(outbox, monkeypatch, ja_enviados, code):
    user = make_user('estourou')
    _sent(user, ja_enviados, 'cheio')
    _deliveries(user, 1, 'recibo', event_code='payment_approved', attempts=4, created_at=timeutil.now())
    _recusa_smtp(monkeypatch, code)
    notifications.process_deliveries()
    linha = _linha('recibo:0')
    assert linha['status'] == 'failed' and linha['attempts'] == 4          # não queimou a última tentativa
    assert linha['next_attempt_at'] == timeutil.now() + timedelta(hours=1)
    assert 'Limite diário' in linha['last_error'] and str(code) in linha['last_error']
    timeutil.set_now(timeutil.now() + timedelta(hours=25))
    monkeypatch.setattr(notifications, 'send_email', lambda *a, **kw: None)
    notifications.process_deliveries()
    assert _linha('recibo:0')['status'] == 'sent'


@pytest.mark.parametrize('evento,idade,code', [('turn_ready', 0, 421), ('payment_approved', 25, 421), ('payment_approved', 0, 550)])
def test_sem_adiamento_para_aviso_urgente_antigo_ou_erro_definitivo(outbox, monkeypatch, evento, idade, code):
    user = make_user('normal')
    _deliveries(user, 1, 'x', event_code=evento, created_at=timeutil.now() - timedelta(hours=idade))
    _recusa_smtp(monkeypatch, code)
    notifications.process_deliveries()
    linha = _linha('x:0')
    assert linha['attempts'] == 1 and linha['next_attempt_at'] == timeutil.now() + timedelta(seconds=30)


def test_erro_smtp_informa_o_codigo(monkeypatch):
    import smtplib

    from app.services import email_provider

    class Recusa:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, msg): raise smtplib.SMTPDataError(421, b'quota de a@exemplo.com')
    monkeypatch.setattr(settings, 'email_provider', 'smtp')
    monkeypatch.setattr(settings, 'smtp_host', 'smtp.invalid')
    monkeypatch.setattr(smtplib, 'SMTP', Recusa)
    with pytest.raises(EmailSendError) as e:
        email_provider.send_email('a@exemplo.com', 's', 't', 'h')
    assert e.value.smtp_code == 421 and str(e.value) == 'SMTP: SMTPDataError 421'


@pytest.mark.parametrize('code,destinatario', [
    (550, True), (554, True), (552, True), (550, False), (501, False), (551, False), (553, False), (535, False),
    (None, False)])   # None: conexão recusada, template ausente
def test_erro_permanente_nunca_entra_na_fila_de_cota(outbox, monkeypatch, code, destinatario):
    user = make_user('invalido')
    _sent(user, 300, 'cheio')
    _deliveries(user, 1, 'x', event_code='payment_approved', created_at=timeutil.now())
    _recusa_smtp(monkeypatch, code, destinatario)
    notifications.process_deliveries()
    linha = _linha('x:0')
    assert linha['attempts'] == 1 and linha['next_attempt_at'] == timeutil.now() + timedelta(seconds=30)
    assert 'Limite' not in linha['last_error']


@pytest.mark.parametrize('code', [450, 451, 452])
def test_recusa_temporaria_no_destinatario_fica_na_fila(outbox, monkeypatch, code):
    # SMTPRecipientsRefused não tem smtp_code: o código vem de .recipients (send_email real, SMTP falso).
    import smtplib

    from app.services import email_provider

    class Recusa:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, msg): raise smtplib.SMTPRecipientsRefused({'a@exemplo.com': (code, b'x')})
    monkeypatch.setattr(settings, 'smtp_host', 'smtp.invalid')
    monkeypatch.setattr(smtplib, 'SMTP', Recusa)
    monkeypatch.setattr(notifications, 'send_email', email_provider.send_email)
    user = make_user('rcpt')
    _deliveries(user, 1, 'x', event_code='payment_approved', created_at=timeutil.now())
    notifications.process_deliveries()
    linha = _linha('x:0')
    assert linha['attempts'] == 0 and linha['next_attempt_at'] == timeutil.now() + timedelta(hours=1)
    assert f'SMTPRecipientsRefused {code}' in linha['last_error'] and 'a@exemplo.com' not in linha['last_error']


@pytest.mark.parametrize('invalido', ['sem-arroba', 'a@b.com,c@d.com'])
def test_alert_email_invalido_vai_para_o_superadmin(outbox, monkeypatch, invalido):
    monkeypatch.setattr(settings, 'alert_email', invalido)
    boss = make_user('dono_inv', roles=('superadmin',))
    _sent(boss, 241, 'cheio')
    email_quota.alert_if_needed()
    assert _alerts(outbox) == [boss['email']]


def test_aviso_que_falha_so_e_repetido_depois_de_1h(outbox, monkeypatch):
    user = make_user('aviso_1h')
    _sent(user, 241, 'cheio')

    def boom(*a, **kw):
        raise OSError('fora')
    with monkeypatch.context() as m:
        m.setattr(email_quota, 'send_email', boom)
        email_quota.alert_if_needed()
    email_quota.alert_if_needed()
    assert outbox == []                                # não paga 15 s de SMTP a cada lote
    timeutil.set_now(timeutil.now() + timedelta(hours=1))
    email_quota.alert_if_needed()
    assert _alerts(outbox) == ['alerta@exemplo.com']


def test_adiado_por_cota_vai_para_o_fim_da_fila(outbox):
    user = make_user('fila')
    _deliveries(user, 1, 'adiado', event_code='payment_approved', next_attempt_at=timeutil.now() - timedelta(hours=1),
                status='failed', last_error=f'{email_quota.DEFERRED_PREFIX}; SMTP')
    _deliveries(user, 1, 'codigo', event_code='verify_email')
    notifications.process_deliveries(limit=1)
    assert _linha('codigo:0')['status'] == 'sent' and _linha('adiado:0')['status'] == 'failed'
