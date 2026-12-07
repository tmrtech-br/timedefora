"""A recuperação limita os consoles do jogo reservado e exclui outros jogos."""
from collections import Counter

from app.core.db import tx
from conftest import at
from test_recuperacao import _falhou_durante_sessao
from test_recovery_queues import add_queue


def test_twelve_same_game_consoles_do_not_hide_other_games(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    for i in range(12):
        _, console = add_queue(world, f'Clone {i:02}', at(2, 8, 31))
        with tx() as conn:
            conn.execute('update console_game_assignments set game_id=%s where console_id=%s',
                         (world['game']['id'], console['id']))
    other, _ = add_queue(world, 'Z outra vaga', at(2, 8, 32))
    response = api.get(f'/reservations/{rid}/recovery')
    assert response.status_code == 200, response.text
    opts = response.json()
    assert opts['same_game']
    assert opts['other_games'] == []
    assert all(o['game_id'] != str(other['id']) for o in opts['suggestions'])
    counts = Counter(o['game_id'] for o in opts['suggestions'])
    assert counts[str(world['game']['id'])] == 2
    assert max(counts.values()) <= 2
    assert len(opts['suggestions']) == 2
    assert len({o['console_id'] for o in opts['suggestions']}) == 2
    assert set(counts) == {str(world['game']['id'])}
    assert opts['suggestions'][0]['game_id'] == str(world['game']['id'])
