"""Card 511 (decisão do dono, opção B): o proprietário reativa a própria conta PSN desativada."""
from app.core.db import one, tx
from conftest import admin_api
from test_owner import _owner
from test_card511_excluir_console_solta_vinculo import _cenario, _desativar


def _status(aid):
    with tx() as conn:
        return one(conn, 'select status from psn_accounts where id=%s', (aid,))['status']


def test_proprietario_reativa_a_propria_conta(world):
    api, user, aid, _, _ = _cenario()
    _desativar(aid)
    r = api.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 200, r.text
    assert r.json()['status'] == _status(aid) == 'pending'          # volta a exigir o login Sony
    with tx() as conn:
        log = one(conn, "select actor_user_id from audit_logs where action='psn.account_owner_reactivated' and record_id=%s", (str(aid),))
    assert log and str(log['actor_user_id']) == str(user['id'])


def test_outro_proprietario_nao_reativa_conta_alheia(world):
    _, _, aid, _, _ = _cenario()
    _desativar(aid)
    intruder, _ = _owner('dono_511_intruso')
    r = intruder.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 404, r.text
    assert _status(aid) == 'disabled'


def test_so_reativa_conta_desativada(world):
    api, _, aid, _, _ = _cenario()
    r = api.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 409 and r.json()['code'] == 'account_not_disabled', r.text


def test_equipe_continua_reativando(world):
    _, _, aid, _, _ = _cenario()
    _desativar(aid)
    admin, _ = admin_api('adm_511_reativa', 'superadmin')
    r = admin.patch(f'/admin/psn-accounts/{aid}', json={'status': 'pending'})
    assert r.status_code == 200, r.text
    assert _status(aid) == 'pending'
