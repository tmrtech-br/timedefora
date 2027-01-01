"""Card 685: aviso em janela quando uma candidatura de streamer é confirmada."""
from datetime import datetime, timedelta
from urllib.parse import quote

from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import one, tx

from conftest import admin_api
from test_card601_candidatura import _apply, _ready  # noqa: F401  (_ready: fixture automática)

LINK = '/admin/streamers?aba=candidaturas'


def _feed(api, since):
    response = api.get(f'/admin/popup-alerts?since={quote(since.isoformat())}')
    assert response.status_code == 200, response.text
    return [i for i in response.json()['items'] if i['kind'] == 'streamer_application']


def _deny(user, key):
    with tx() as conn:
        conn.execute('insert into user_permissions(user_id, overrides) values (%s,%s)',
                     (user['id'], Jsonb({key: False})))


def test_aparece_so_depois_de_confirmar_uma_vez_e_sem_dado_pessoal(world):
    api, _ = admin_api('adm_685', 'admin')
    before = timeutil.now()
    _apply(confirm=False)
    assert _feed(api, before) == []
    _apply('outra@exemplo.com')
    items = _feed(api, before)
    with tx() as conn:
        row = one(conn, "select * from streamer_applications where status='new'")
    assert len(items) == 1
    item = items[0]
    assert set(item) == {'id', 'kind', 'title', 'text', 'link', 'at'}
    assert item['id'] == f"streamer_application:{row['id']}"
    assert item['title'] == 'Nova candidatura de streamer'
    assert item['text'] == 'Aguardando análise.'
    assert item['link'] == f"{LINK}&aviso={row['id']}"   # endereço próprio: o clique sempre navega
    assert datetime.fromisoformat(item['at']) == row['email_confirmed_at']
    # Nada do candidato sai no aviso.
    for value in (row['name'], row['email'], row['channel_url']):
        assert value not in str(item)


def test_duplicada_automatica_nao_aparece(world):
    api, _ = admin_api('adm_685', 'admin')
    before = timeutil.now()
    _apply()
    first = _feed(api, before)
    _apply('marina+2@exemplo.com')
    with tx() as conn:
        assert one(conn, "select count(*) as n from streamer_applications where duplicate_auto")['n'] == 1
    assert _feed(api, before) == first and len(first) == 1


def test_respeita_a_permissao_da_fila(world):
    before = timeutil.now()
    _apply()
    chief, _ = admin_api('chefe_685', 'admin')
    boss, boss_user = admin_api('dono_685', 'superadmin')
    no_money, no_money_user = admin_api('semfin_685', 'admin')
    no_route, no_route_user = admin_api('semfila_685', 'admin')
    _deny(no_money_user, 'menu:financeiro')
    _deny(no_route_user, 'action:GET:/admin/streamers/applications')
    assert len(_feed(chief, before)) == 1
    assert _feed(no_money, before) == []
    assert _feed(no_route, before) == []
    _deny(boss_user, 'menu:financeiro')   # superadministrador vê mesmo assim
    assert len(_feed(boss, before)) == 1


def test_respeita_o_cursor_since(world, monkeypatch):
    api, _ = admin_api('adm_685', 'admin')
    start = timeutil.now()
    _apply()
    monkeypatch.setattr(timeutil, 'now', lambda: start + timedelta(minutes=10))
    assert len(_feed(api, start)) == 1
    assert _feed(api, start + timedelta(minutes=5)) == []
    assert api.get('/admin/popup-alerts').json()['items'] == []
