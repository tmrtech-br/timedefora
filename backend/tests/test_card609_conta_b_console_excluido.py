"""Card 609: excluir o console solta a conta B do multiplayer (ela volta a servir em outro console)."""
from psycopg.types.json import Jsonb

from app.core.db import all_, insert, one, tx
from conftest import enrollment_payload, login
from test_mel0049_multiplayer import _setup

FLAGS = '''select multiplayer_sale_enabled, guest_psn_account_id, multiplayer_primary_suspended,
    multiplayer_primary_needs_review, owner_review_status from consoles where id=%s'''


def _console_com_conta_b(world, *, venda: bool):
    owner, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)",
                     (Jsonb([str(owner['id'])]),))
        conn.execute('''update consoles set guest_psn_account_id=%s, multiplayer_sale_enabled=%s,
            multiplayer_primary_suspended=%s, multiplayer_primary_needs_review=%s where id=%s''',
                     (guest, venda, not venda, not venda, cid))
    api = login(owner)
    r = api.post('/owner/enrollment', json=enrollment_payload(api.get('/owner/terms').json()))
    assert r.status_code == 200, r.text
    return api, cid, str(guest)


def _solto(cid):
    with tx() as conn:
        row = one(conn, FLAGS, (cid,))
    assert row['guest_psn_account_id'] is None
    assert row['multiplayer_sale_enabled'] is False
    assert row['multiplayer_primary_suspended'] is False
    assert row['multiplayer_primary_needs_review'] is False


def test_excluir_console_solta_conta_b_e_exclusao_da_conta_nao_avisa_nada(world):
    api, cid, guest = _console_com_conta_b(world, venda=True)
    r = api.delete(f'/owner/consoles/{cid}')
    assert r.status_code == 200, r.text
    _solto(cid)
    r = api.delete(f'/owner/psn-accounts/{guest}', json={'reason': 'console excluido'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        assert not all_(conn, 'select id from psn_accounts where id=%s', (guest,))
        # Sem o vínculo órfão, apagar a conta não anuncia "venda multiplayer desativada" de um console excluído.
        assert not all_(conn, "select 1 from notifications where event_code='multiplayer_account_changed'")


def test_conta_b_volta_a_servir_em_outro_console(world):
    api, cid, guest = _console_com_conta_b(world, venda=True)
    assert api.delete(f'/owner/consoles/{cid}').status_code == 200
    agent = world['agent']['id']
    with tx() as conn:
        owner = one(conn, 'select owner_user_id from consoles where id=%s', (cid,))['owner_user_id']
        other = insert(conn, 'consoles', {'code': 'PS5-609', 'name': 'PS5 609', 'platform_id': world['platform']['id'],
                       'status': 'offline', 'owner_user_id': owner, 'agent_id': agent})['id']
        insert(conn, 'console_connection_configs', {'console_id': other, 'method': 'simulated', 'agent_id': agent,
               'connection_status': 'offline'})
        conn.execute('update consoles set guest_psn_account_id=%s, multiplayer_sale_enabled=true where id=%s',
                     (guest, other))


def test_excluir_console_com_venda_suspensa_limpa_os_marcadores(world):
    api, cid, _ = _console_com_conta_b(world, venda=False)
    r = api.delete(f'/owner/consoles/{cid}')
    assert r.status_code == 200, r.text
    _solto(cid)
