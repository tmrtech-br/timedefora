"""Card 500 (QA): estado "agora" do console na página do jogo (livre, em uso ou fora do ar), sem nome de quem joga."""
from datetime import datetime

from app.core.db import tx
from conftest import at, login, make_user, reserve, pay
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


# Revisão do PR 699: console ocupado sem sessão em andamento nunca é "fora do ar".

def test_reserva_de_outro_jogador_no_checkout_nao_e_fora_do_ar(world, freeze):
    freeze(at(2, 8, 1))
    assert reserve(login(make_user('jogador_um')), world, 30).status_code == 201
    status = _now_status()
    assert status['state'] == 'busy'
    assert _dt(status['until']) > at(2, 8, 1)
    assert status['started_at'] is None and status['ends_at'] is None


def test_reserva_paga_que_comeca_em_seis_minutos_nao_e_fora_do_ar(world, freeze):
    freeze(at(2, 8, 0))
    api = login(make_user('jogador_um'))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 8, 30))
    assert r.status_code == 201, r.text
    assert pay(api, r.json()['id']).status_code == 200
    freeze(at(2, 8, 24))
    status = _now_status()
    assert status['state'] == 'busy'
    assert _dt(status['until']) == at(2, 9, 0)


def test_preparacao_depois_da_sessao_nao_e_fora_do_ar(world, freeze):
    with tx() as conn:
        conn.execute("update global_settings set value='10' where key='setup_minutes'")
    freeze(at(2, 8, 0))
    _reserve_queue_and_pay(login(make_user('jogador_um')), world['game']['id'], 10)
    freeze(at(2, 8, 12))
    status = _now_status()
    assert status['state'] == 'busy'
    assert at(2, 8, 12) < _dt(status['until']) <= at(2, 8, 21)


def test_bloqueio_em_andamento_continua_fora_do_ar(world, freeze):
    freeze(at(2, 8, 5))
    with tx() as conn:
        conn.execute("insert into blackout_windows(console_id, starts_at, ends_at) values (%s,%s,%s)",
                     (world['console']['id'], at(2, 8), at(2, 9)))
    status = _now_status()
    assert status['state'] == 'off'
    assert _dt(status['until']) == at(2, 9, 0)
