"""BUG-0104: o contador da sala de espera não pode mostrar um fim que depois salta quando a sessão é liberada."""
from app import worker
from app.core.db import one, tx
from app.services import scheduling
from app.services.settings_store import get_settings

from conftest import at, login, make_user, pay, reserve


def test_contador_antes_da_sessao_ja_inclui_tempo_extra_do_join(world, freeze):
    freeze(at(2, 8, 0))
    with tx() as conn:
        conn.execute("update global_settings set value='15' where key='join_bonus_seconds'")
    user = login(make_user('contador'))
    rid = reserve(user, world, 10).json()['id']
    assert pay(user, rid).status_code == 200
    with tx() as conn:
        bonus = scheduling.join_bonus(get_settings(conn))
        conn.execute("""insert into console_preparations(reservation_id, console_id, status, ready_at)
                        select id, console_id, 'ready', %s from reservations where id=%s
                        on conflict (reservation_id) do update set status='ready', ready_at=excluded.ready_at""",
                     (at(2, 8, 0), rid))
        before = one(conn, 'select ends_at, blocked_until from reservations where id=%s', (rid,))
    assert bonus.total_seconds() > 0
    room = user.get(f'/reservations/{rid}/waiting-room').json()
    assert room['console_ready'] is True
    expected = min(before['ends_at'] + bonus, before['blocked_until'])
    assert room['contract_ends_at'] == expected.isoformat()
    worker.tick()  # libera a sessão: o fim definitivo da reserva é o mesmo que a tela já mostrava
    after = user.get(f'/reservations/{rid}/waiting-room').json()
    assert after['contract_ends_at'] == room['contract_ends_at'] == after['ends_at']


def test_contador_sem_console_pronto_usa_fim_da_reserva(world, freeze):
    freeze(at(2, 7, 0))
    user = login(make_user('contador2'))
    rid = reserve(user, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(user, rid).status_code == 200
    room = user.get(f'/reservations/{rid}/waiting-room').json()
    assert room['console_ready'] is False and room['contract_ends_at'] == room['ends_at']
