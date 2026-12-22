"""Console de proprietário cobra por minuto: a tela precisa do intervalo livre, não só dos múltiplos de 5."""
import pytest

from app.core import timeutil
from app.core.db import insert, tx
from conftest import add_pix, login, make_user


def _owner_console(world, *, low=10, high=60, platform_rate=0):
    owner = make_user('dono_minutos', roles=('owner',))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('''update consoles set owner_user_id=%s, network_tested_at=%s,
                        network_download_mbps=50, network_upload_mbps=15 where id=%s''',
                     (owner['id'], timeutil.now(), cid))
        insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'owner_user_id': owner['id'], 'label': 'QA',
                                      'account_id': 'KgAAAAAAAAA=', 'status': 'linked',
                                      'sony_tested_at': timeutil.now()})
        add_pix(conn, owner['id'])
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': low, 'max_minutes': high,
                                             'rate_unit': 'minute', 'rate_cents': 100})
        conn.execute("""insert into global_settings(key, value) values ('booking_rate_cents_per_minute', %s)
                        on conflict (key) do update set value=excluded.value""", (str(platform_rate),))


def _detail():
    api = login(make_user('jogador_minutos'))
    return api, api.get('/catalog/games/gta-vi').json()['availability']['consoles'][0]


@pytest.mark.parametrize('platform_rate', [0, 100])
def test_console_de_proprietario_informa_intervalo_de_minutos(world, platform_rate):
    _owner_console(world, low=11, high=60, platform_rate=platform_rate)
    api, console = _detail()
    assert (console['queue_min_minutes'], console['queue_max_minutes']) == (11, 60)
    quote = api.get('/catalog/games/gta-vi/quote?minutes=13&mode=queue').json()
    assert quote['available'] and quote['price_cents'] == 1300


def test_console_da_plataforma_com_pacotes_nao_ganha_intervalo(world):
    _, console = _detail()
    assert 'queue_max_minutes' not in console and 'queue_min_minutes' not in console
