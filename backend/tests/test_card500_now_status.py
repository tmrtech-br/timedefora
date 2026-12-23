"""Card 500 (QA): estado "agora" do console na página do jogo (livre, em uso ou fora do ar), sem nome de quem joga."""
from datetime import datetime

from conftest import at, login, make_user
from test_bug0096_queue_by_game import _add_game_on_console, _reserve_queue_and_pay


def _now_status(slug='gta-vi'):
    from conftest import Api
    r = Api().get(f'/catalog/games/{slug}')
    assert r.status_code == 200, r.text
    return r.json()['availability']['consoles'][0]['now_status']


def _dt(value):
    return datetime.fromisoformat(value)


def test_fora_do_ar_antes_da_janela_diz_quando_volta(world):
    status = _now_status()
    assert status['state'] == 'off'
    assert _dt(status['until']) == at(2, 8, 0)
    assert status['started_at'] is None and status['ends_at'] is None
    assert [_dt(s) for s in status['slots'][:2]] == [at(2, 8, 0), at(2, 8, 30)]
    assert status['waiting'] == 0


def test_livre_agora_dentro_da_janela(world, freeze):
    freeze(at(2, 8, 20))
    status = _now_status()
    assert status['state'] == 'free'
    assert status['slots'] and all(_dt(s) >= at(2, 8, 20) for s in status['slots'])
    assert len(status['slots']) <= 4


def test_em_uso_mostra_fim_e_fila_sem_nome_tambem_em_outro_jogo(world, freeze):
    _add_game_on_console(world, 'elden-ring', 'Elden Ring')
    freeze(at(2, 8, 0))
    _reserve_queue_and_pay(login(make_user('jogador_um')), world['game']['id'], 30)
    _reserve_queue_and_pay(login(make_user('jogador_dois')), world['game']['id'], 10)
    freeze(at(2, 8, 20))
    status = _now_status('elden-ring')
    assert status['state'] == 'busy'
    assert _dt(status['started_at']) < at(2, 8, 20) < _dt(status['ends_at'])
    assert _dt(status['until']) >= _dt(status['ends_at'])
    assert status['waiting'] == 1
    assert 'jogador' not in str(status)
