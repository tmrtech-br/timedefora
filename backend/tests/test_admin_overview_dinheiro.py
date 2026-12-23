"""Card 503 (A2): a Visão geral não envia dinheiro para quem não tem acesso ao Financeiro."""
from conftest import admin_api, at, login, make_user, reserve


def test_visao_geral_sem_dinheiro_para_operador(world):
    operator, _ = admin_api(username='operador_visao', role='operator')
    boss, _ = admin_api(username='admin_visao', role='admin')

    hidden = operator.get('/admin/overview').json()
    assert hidden['money_visible'] is False and hidden['previous_revenue_month'] is None
    assert 'revenue_month' not in hidden['kpis'] and 'revenue_today' not in hidden['kpis']
    assert all('revenue_cents' not in row for row in [*hidden['daily'], *hidden['top_games_month']])
    assert hidden['daily'] and 'minutes' in hidden['daily'][0]

    visible = boss.get('/admin/overview').json()
    assert visible['money_visible'] is True
    assert 'revenue_month' in visible['kpis'] and 'revenue_cents' in visible['daily'][0]


def test_reservas_sem_total_para_operador(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('jogador_total'))
    assert reserve(player, world, 10, 'scheduled', at(2, 9)).status_code == 201
    operator, _ = admin_api(username='operador_total', role='operator')
    boss, _ = admin_api(username='admin_total', role='admin')
    hidden, visible = operator.get('/admin/reservations').json(), boss.get('/admin/reservations').json()
    assert hidden and all('total_cents' not in row for row in hidden)
    assert visible and all('total_cents' in row for row in visible)


def test_reservas_paginadas_sem_total_nem_ordem_por_total_para_operador(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('jogador_ordem'))
    # a mais longa (mais cara) vem antes no calendário: a ordem por total difere da ordem padrão
    assert reserve(player, world, 30, 'scheduled', at(2, 9)).status_code == 201
    assert reserve(player, world, 10, 'scheduled', at(2, 9, 40)).status_code == 201
    operator, _ = admin_api(username='operador_ordem', role='operator')
    boss, _ = admin_api(username='admin_ordem', role='admin')
    params = {'paged': 'true', 'sort': 'total_cents', 'direction': 'desc'}
    hidden = operator.get('/admin/reservations', params=params).json()
    visible = boss.get('/admin/reservations', params=params).json()
    assert hidden['total'] == visible['total'] == 2
    assert all('total_cents' not in row for row in hidden['items'])
    assert [r['total_cents'] for r in visible['items']] == sorted((r['total_cents'] for r in visible['items']), reverse=True)
    default = operator.get('/admin/reservations', params={'paged': 'true'}).json()
    assert [r['id'] for r in hidden['items']] == [r['id'] for r in default['items']]
