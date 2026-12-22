"""Cota diária da Brevo (300/dia): aviso ao passar de 240, no máximo um a cada 24 h."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core import timeutil
from app.core.db import insert, tx
from app.services import email_quota, notifications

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
    email_quota.alert_if_needed()
    assert _alerts(outbox) == ['alerta@exemplo.com']


def test_sem_alert_email_vai_para_o_superadmin(outbox, monkeypatch):
    monkeypatch.setattr(settings, 'alert_email', '')
    boss = make_user('dono_cota', roles=('superadmin',))
    _sent(boss, 241, 'cheio')
    email_quota.alert_if_needed()
    assert _alerts(outbox) == [boss['email']]
