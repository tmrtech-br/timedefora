"""Card 511 (decisão do dono, opção B): o proprietário reativa a própria conta PSN desativada por ele, nunca a da equipe."""
import uuid

from app.core.db import audit_event, insert, one, tx
from conftest import admin_api
from test_owner import _owner
from test_card511_excluir_console_solta_vinculo import _cenario, _desativar


def _status(aid):
    with tx() as conn:
        return one(conn, 'select status from psn_accounts where id=%s', (aid,))['status']


MENSAGEM_EQUIPE = 'Esta conta foi desativada pela equipe. Fale com a equipe para reativar.'


def _desativar_pelo_dono(aid):
    """O dono que também é superadministrador desativa a própria conta pela rota da equipe."""
    from types import SimpleNamespace
    from app.routers import psn_accounts
    with tx() as conn:
        dono = str(one(conn, 'select owner_user_id from psn_accounts where id=%s', (aid,))['owner_user_id'])
    psn_accounts.change_account(uuid.UUID(str(aid)), psn_accounts.ChangeAccount(status='disabled'),
                                SimpleNamespace(user_id=dono, has=lambda role: True))


def _marcada_pela_equipe(api, aid):
    return next(a for a in api.get('/owner/psn-accounts').json() if a['id'] == str(aid))['disabled_by_team']


def test_conta_desativada_pela_equipe_o_dono_nao_reativa(world):
    api, _, aid, _, _ = _cenario()
    _desativar(aid)
    r = api.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 409 and r.json()['code'] == 'psn_disabled_by_team', r.text
    assert r.json()['detail'] == MENSAGEM_EQUIPE
    assert _status(aid) == 'disabled' and _marcada_pela_equipe(api, aid) is True
    with tx() as conn:
        log = one(conn, "select details from audit_logs where action='psn.account_disable_requested' and record_id=%s", (str(aid),))
        assert log['details'] == {'by': 'team'}
        assert not one(conn, "select 1 from audit_logs where action='psn.account_owner_reactivated' and record_id=%s", (str(aid),))


def test_conta_antiga_sem_registro_vale_como_equipe(world):
    api, _, aid, _, _ = _cenario()
    with tx() as conn:
        conn.execute("update psn_accounts set status='disabled' where id=%s", (aid,))
    r = api.post(f'/owner/psn-accounts/{aid}/reactivate')
    assert r.status_code == 409 and r.json()['code'] == 'psn_disabled_by_team', r.text
    assert _marcada_pela_equipe(api, aid) is True


def test_equipe_desativando_depois_do_dono_bloqueia(world):
    api, _, aid, _, _ = _cenario()
    _desativar_pelo_dono(aid)
    assert _marcada_pela_equipe(api, aid) is False
    _desativar(aid)
    assert api.post(f'/owner/psn-accounts/{aid}/reactivate').status_code == 409
    assert _status(aid) == 'disabled'


def test_proprietario_reativa_a_propria_conta(world):
    api, user, aid, _, _ = _cenario()
    _desativar_pelo_dono(aid)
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


def test_conta_reativada_nao_volta_pelo_teste_sem_novo_login(world, monkeypatch):
    from app.core import security
    from app.routers import psn_accounts
    api, _, aid, _, _ = _cenario()
    with tx() as conn:
        conn.execute("""update psn_accounts set credentials_enc=%s, sony_tested_at=now(), status='linked'
                        where id=%s""", (security.encrypt('{"refresh_token": "antigo"}'), aid))
    _desativar_pelo_dono(aid)
    sony = []
    monkeypatch.setattr(psn_accounts.psn_oauth, 'refresh', lambda token: sony.append(token))
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda target, suffix, *a, **k: sony.append(suffix) or {'ok': True})
    assert api.post(f'/owner/psn-accounts/{aid}/reactivate').status_code == 200
    sony.clear()
    r = api.post(f'/owner/psn-accounts/{aid}/test')
    assert r.status_code == 200 and r.json()['ok'] is False, r.text
    assert sony == [] and _status(aid) == 'pending'
    with tx() as conn:
        row = one(conn, 'select credentials_enc, sony_tested_at from psn_accounts where id=%s', (aid,))
    assert row['credentials_enc'] is None and row['sony_tested_at'] is None


def test_conta_no_agente_reativada_so_volta_com_novo_login(world, monkeypatch):
    """O agente ainda guarda o token antigo; o servidor não pode aceitá-lo como novo login."""
    from app.core import security
    from app.routers import psn_accounts
    api, _, aid, _, _ = _cenario()
    with tx() as conn:
        agent = insert(conn, 'console_agents', {'name': 'agente-511', 'host_name': 'pc', 'is_simulated': False,
                                               'status': 'online'})
        conn.execute('update psn_accounts set agent_id=%s where id=%s', (agent['id'], aid))
    _desativar_no_banco(aid)
    calls = []
    monkeypatch.setattr(psn_accounts, '_agent_target', lambda conn, row: ('http://agente', 'token'))
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda target, suffix, *a, **k: calls.append(suffix) or {
        'ok': True, 'account': {'online_id': 'x', 'account_id': 'y'}})
    assert api.post(f'/owner/psn-accounts/{aid}/reactivate').status_code == 200
    calls.clear()
    r = api.post(f'/owner/psn-accounts/{aid}/test')
    assert r.status_code == 200 and r.json()['ok'] is False, r.text
    assert calls == [] and _status(aid) == 'pending'

    # Depois do novo login Sony o teste volta a funcionar.
    monkeypatch.setattr(psn_accounts.psn_oauth, 'login',
                        lambda url: ({'access_token': 'N', 'refresh_token': 'N2', 'expires_at': 9999999999},
                                     {'online_id': 'x', 'account_id': 'y'}))
    api.post(f'/owner/psn-accounts/{aid}/login/start')
    r = api.post(f'/owner/psn-accounts/{aid}/login/finish', json={'redirect_url': 'https://remoteplay.dl.playstation.net/remoteplay/redirect?code=abc'})
    assert r.status_code == 200, r.text
    r = api.post(f'/owner/psn-accounts/{aid}/test')
    assert r.status_code == 200 and r.json()['ok'] is True, r.text
    assert calls == ['/import/credentials', '/test'] and _status(aid) == 'linked'


def _desativar_no_banco(aid):
    with tx() as conn:
        conn.execute("update psn_accounts set status='disabled', sony_tested_at=now() where id=%s", (aid,))
        audit_event(conn, 'psn.account_disable_requested', 'psn_accounts', aid, details={'by': 'owner'})
