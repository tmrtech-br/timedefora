"""Entrada fria: cache curto do detalhe do jogo só para visitante, e cotação lendo os parâmetros uma vez."""
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace

import psycopg
import pytest

from app.core import public_cache, timeutil
from app.core.db import tx
from conftest import Api, admin_api, login, make_user, pay, reserve

CDN = 'vercel-cdn-cache-control'
DETAIL = '/catalog/games/gta-vi'
PUBLIC = DETAIL + '?part=public'


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv('PUBLIC_CACHE_TTL_SECONDS', '10')
    public_cache.clear()
    yield
    public_cache.clear()


def _describe(world, text):
    """Muda o jogo direto no banco, sem avisar o cache (como faria outro processo)."""
    with tx() as conn:
        conn.execute('update games set description=%s where id=%s', (text, world['game']['id']))


def test_visitante_recebe_copia_por_ate_cinco_segundos(world, cache_on, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(public_cache, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    anon = Api()
    _describe(world, 'primeira')
    first = anon.get(PUBLIC).json()
    _describe(world, 'segunda')
    clock[0] += 4.9
    later = timeutil.now() + timedelta(seconds=3)
    monkeypatch.setattr(timeutil, 'now', lambda: later)
    hit = anon.get(PUBLIC).json()
    assert hit['description'] == 'primeira'
    assert hit['availability']['server_time'] == later.isoformat() != first['availability']['server_time']  # relógio sempre novo
    clock[0] += 0.2
    assert anon.get(PUBLIC).json()['description'] == 'segunda'


def test_logado_e_pedido_com_data_nao_usam_cache(world, cache_on):
    anon, player = Api(), login(make_user('dono_detalhe'))
    _describe(world, 'antiga')
    assert anon.get(PUBLIC).json()['description'] == 'antiga'
    _describe(world, 'nova')
    day = anon.get(PUBLIC).json()['availability']['server_time'][:10]
    for url in (DETAIL, PUBLIC):
        assert player.get(url).json()['description'] == 'nova', url
    assert anon.get(f'{DETAIL}?date={day}').json()['description'] == 'nova'
    assert anon.get(PUBLIC).json()['description'] == 'antiga'


def test_dado_do_usuario_nunca_entra_na_copia(world, cache_on):
    anon, player = Api(), login(make_user('dono_fila'))
    assert player.put(f"/me/favorites/{world['game']['id']}").status_code < 300
    r = reserve(player, world, 10)
    assert r.status_code < 300, r.text
    assert pay(player, r.json()['id']).status_code == 200

    def mine(data):
        return [q for c in data['availability']['consoles'] for q in c['queue'] if q['is_me']]

    # Logado primeiro: a resposta dele não pode alimentar a cópia do visitante.
    own = player.get(DETAIL).json()
    assert own['is_favorite'] and own['cancellation_accepted'] and mine(own)
    for url in (DETAIL, PUBLIC):
        data = anon.get(url).json()
        assert not data['is_favorite'] and not data['cancellation_accepted'] and not mine(data), url
    own = player.get(DETAIL).json()
    assert own['is_favorite'] and mine(own)


def test_cdn_so_na_url_publica_de_visitante_sem_data(world, cache_on):
    anon, player = Api(), login(make_user('cdn_detalhe'))
    ok = anon.get(PUBLIC)
    assert ok.headers[CDN] == 'max-age=5, stale-while-revalidate=10' and ok.headers['cache-control'] == 'no-store'
    day = ok.json()['availability']['server_time'][:10]
    # A URL sem `part` é a de quem tem conta: se a CDN a guardasse, o logado receberia a cópia do visitante.
    for client, url in ((anon, DETAIL), (anon, f'{PUBLIC}&date={day}'), (player, PUBLIC), (player, DETAIL),
                        (anon, '/catalog/games/nao-existe?part=public')):
        assert CDN not in client.get(url).headers, url


def test_404_e_erro_nao_ficam_guardados(world, cache_on, monkeypatch):
    from app.services import catalog
    anon = Api()
    assert anon.get('/catalog/games/chegando?part=public').status_code == 404
    with tx() as conn:
        conn.execute("update games set slug='chegando' where id=%s", (world['game']['id'],))
    assert anon.get('/catalog/games/chegando?part=public').status_code == 200

    public_cache.clear()
    original = catalog.card
    monkeypatch.setattr(catalog, 'card', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('falha de teste')))
    try:
        assert anon.get('/catalog/games/chegando?part=public').status_code == 500
    except RuntimeError:
        pass  # o cliente de teste pode propagar a exceção em vez de responder 500
    monkeypatch.setattr(catalog, 'card', original)
    assert anon.get('/catalog/games/chegando?part=public').status_code == 200


def test_cotacao_le_os_parametros_uma_vez(world, monkeypatch):
    seen = []
    original = psycopg.Cursor.execute

    def execute(self, query, *args, **kwargs):
        seen.append(' '.join(str(query).split()))
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, 'execute', execute)
    r = Api().get(f'{DETAIL}/quote?minutes=10&mode=queue')
    assert r.status_code == 200 and r.json()['available'], r.text
    assert seen.count('select key, value from global_settings') == 1, seen


def test_authorization_no_detalhe_nao_vai_para_a_cdn(world, cache_on):
    anon = Api()
    r = anon.get(PUBLIC, headers={'Authorization': 'Bearer qualquer'})
    assert r.status_code == 200 and CDN not in r.headers
    assert not r.json()['is_favorite']


def test_editar_o_jogo_no_admin_descarta_a_copia(world, cache_on):
    anon = Api()
    admin, _ = admin_api()
    _describe(world, 'antes')
    assert anon.get(PUBLIC).json()['description'] == 'antes'
    r = admin.patch(f"/admin/games/{world['game']['id']}", json={'description': 'editada no painel'})
    assert r.status_code == 200, r.text
    assert anon.get(PUBLIC).json()['description'] == 'editada no painel'


def test_cotacao_igual_com_e_sem_leitura_unica_dos_parametros(world, monkeypatch):
    from app.routers import catalog as routes
    snapshot = routes.settings_snapshot
    anon = Api()
    start = '2026-12-02T08:00:00-03:00'.replace(':', '%3A').replace('+', '%2B')
    queries = [f'mode=queue&minutes={m}' for m in (10, 30, 45)]
    queries += [f'mode=scheduled&minutes={m}&start_at={start}' for m in (10, 30, 45)]
    queries += [f'mode=scheduled&minutes=10&start_at={start}&duration_limit=true', 'mode=scheduled&minutes=10',
                'mode=queue&minutes=10&date=2026-12-02', 'mode=invalido&minutes=10']

    def all_quotes():
        out = []
        for enabled in (False, True):
            monkeypatch.setattr(routes, 'settings_snapshot', snapshot if enabled else nullcontext)
            responses = [anon.get(f'{DETAIL}/quote?{q}') for q in queries]
            out.append([(r.status_code, r.json()) for r in responses])
        assert out[0] == out[1]
        return out[1]

    before = all_quotes()
    assert any(body.get('available') for _, body in before) and any(body.get('max_minutes') for _, body in before)
    with tx() as conn:  # parâmetro mudado direto no banco: o pedido seguinte já tem de ver o valor novo
        conn.execute("insert into global_settings(key, value) values ('sales_paused', 'true') on conflict (key) do update set value=excluded.value")
    assert all_quotes() != before

