"""Card 503 (A2): a Visão geral não envia dinheiro para quem não tem acesso ao Financeiro."""
from conftest import admin_api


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
