"""Card 503 (A20): a tela de Preços lê o que vale acima dos pacotes."""
from conftest import admin_api, login, make_user


def test_precos_dos_proprietarios_somente_leitura_para_equipe(world):
    operator, _ = admin_api(username='operador_precos', role='operator')
    body = operator.get('/admin/packages/owner-rates')
    assert body.status_code == 200, body.text
    assert isinstance(body.json()['per_minute_cents'], int) and isinstance(body.json()['rates'], list)
    assert login(make_user('jogador_precos')).get('/admin/packages/owner-rates').status_code == 403
