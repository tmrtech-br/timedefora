"""Card 612: sino ao confirmar a candidatura e resumo diário por e-mail para a equipe."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import all_, tx
from app.services import email_quota, notifications, streamer_applications

from conftest import admin_api, make_user
from test_card601_candidatura import _apply, _ready, _setting  # noqa: F401  (_ready: fixture automática)

PII = ('Marina', 'marina', 'twitch', '@exemplo')


def _rows(sql, params=()):
    with tx() as conn:
        return all_(conn, sql, params)


def _bell():
    return _rows("select n.*, u.username from notifications n join users u on u.id=n.user_id "
                 "where n.event_code='streamer_application' order by u.username")


def _digests():
    return _rows("select * from notification_deliveries where event_code='streamer_applications_digest' "
                 "order by to_address")


def _deny(user, key):
    with tx() as conn:
        conn.execute('insert into user_permissions(user_id, overrides) values (%s,%s)',
                     (user['id'], Jsonb({key: False})))


def _at(monkeypatch, hour, days=1):
    """Relógio em `days` dias à frente, na hora local pedida."""
    moment = (timeutil.now().astimezone(timeutil.TZ) + timedelta(days=days)).replace(hour=hour, minute=0)
    monkeypatch.setattr(timeutil, 'now', lambda: moment)


@pytest.fixture
def team(world):
    with tx() as conn:   # só a equipe deste teste
        conn.execute("""update role_assignments set revoked_at=now() where revoked_at is null and role_id in
            (select id from roles where code in ('admin','superadmin'))""")
    users = {name: make_user(f'{name}_612', f'{name}_612@teste.invalid', roles=(role,))
             for name, role in (('dono', 'superadmin'), ('chefe', 'admin'), ('semfin', 'admin'),
                                ('operador', 'operator'), ('cliente', 'client'))}
    _deny(users['semfin'], 'menu:financeiro')
    return users


def test_sino_so_ao_confirmar_sem_dado_pessoal_e_so_para_quem_ve_streamers(team):
    _apply(confirm=False)
    assert _bell() == []
    _apply('outra@exemplo.com')
    sent = _bell()
    assert [n['username'] for n in sent] == ['chefe_612', 'dono_612']
    for n in sent:
        assert n['title'] == 'Nova candidatura de streamer'
        assert n['link'] == '/admin/streamers?aba=candidaturas'
        assert not any(word in n['title'] + n['body'] for word in PII + ('outra',))
    assert _rows("select 1 from notification_deliveries where event_code='streamer_application'") == []


def test_duplicada_automatica_nao_avisa_e_preferencia_desligada_e_respeitada(team):
    with tx() as conn:
        conn.execute('insert into notification_preferences(user_id, in_app_enabled) values (%s,false) '
                     'on conflict (user_id) do update set in_app_enabled=false',
                     (team['chefe']['id'],))
    _apply()
    _apply('marina+2@exemplo.com')
    assert [n['username'] for n in _bell()] == ['dono_612']


def test_falha_no_aviso_nao_desfaz_a_confirmacao(team, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError('x')
    monkeypatch.setattr(notifications, 'notify', broken)
    _apply()
    assert [r['status'] for r in _rows('select status from streamer_applications')] == ['new']


def test_resumo_um_por_dia_so_com_novidade_e_so_com_a_contagem(team, monkeypatch):
    _apply()
    _apply('bruno@exemplo.com')
    _at(monkeypatch, 8)
    assert streamer_applications.send_digest() == 0 and _digests() == []
    _at(monkeypatch, 9)
    assert streamer_applications.send_digest() == 2
    assert streamer_applications.send_digest() == 0
    mails = _digests()
    assert [m['to_address'] for m in mails] == ['chefe_612@teste.invalid', 'dono_612@teste.invalid']
    notifications.process_deliveries()
    sent = _rows("select * from dev_mailbox where subject='Candidaturas de streamer aguardando análise'")
    assert len(sent) == 2
    for m in sent:
        assert '2 novas candidaturas de streamer aguardando análise' in m['body_text']
        assert '/admin/streamers?aba=candidaturas' in m['body_text']
        assert not any(word in m['body_text'] for word in ('Marina', 'marina', 'bruno', 'twitch', '@exemplo'))
    # Dia seguinte sem novidade: nada, mesmo com as duas ainda aguardando.
    _at(monkeypatch, 9, days=1)
    assert streamer_applications.send_digest() == 0 and len(_digests()) == 2


def test_resumo_nao_sai_com_candidatura_fechada_nem_com_a_cota_apertada(team, monkeypatch):
    _apply()
    _at(monkeypatch, 10)
    _setting('streamer_applications_enabled', False)
    assert streamer_applications.send_digest() == 0
    _setting('streamer_applications_enabled', True)
    with monkeypatch.context() as patch:
        patch.setattr(email_quota, 'sent_last_24h', lambda conn: email_quota.ALERT_ABOVE)
        assert streamer_applications.send_digest() == 0
    assert _digests() == []
    assert streamer_applications.send_digest() == 1     # o dia não foi marcado: sai quando a cota libera
    assert '1 nova candidatura de streamer' in _digests()[0]['payload']['resumo']


def test_hora_do_resumo_so_superadmin_altera(world):
    url = '/admin/settings/streamer_digest_hour'
    assert admin_api('chefe2_612', role='admin')[0].put(url, json={'value': 7}).status_code == 403
    boss = admin_api('dono2_612')[0]
    assert boss.put(url, json={'value': 24}).status_code == 422
    assert boss.put(url, json={'value': 7}).status_code == 200
