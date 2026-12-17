"""Card 387/396 fase 1B: vínculo Sony só vale após teste bem-sucedido; rascunho segue salvando."""
import pytest

from app.core import security
from app.core.db import insert, tx
from app.core.errors import AppError
from app.routers import psn_accounts
from app.services import psapp_flow, psn_oauth
from test_owner import _create_existing_ps4_console, _owner


def _tested(aid):
    with tx() as conn:
        return conn.execute('select sony_tested_at t, status s from psn_accounts where id=%s', (aid,)).fetchone()


def test_migracao_coluna_nullable_e_contas_linked_existentes_preservadas(world):
    with tx() as conn:
        col = conn.execute("""select is_nullable, data_type from information_schema.columns
                              where table_name='psn_accounts' and column_name='sony_tested_at'""").fetchone()
        assert col == {'is_nullable': 'YES', 'data_type': 'timestamp with time zone'}
        acc = insert(conn, 'psn_accounts', {'label': 'legada', 'status': 'linked', 'agent_id': world['agent']['id']})
        assert conn.execute('select sony_tested_at from psn_accounts where id=%s', (acc['id'],)).fetchone()['sony_tested_at'] is None
        # mesmo trecho de backfill da migração 108: conta linked ganha o aceite, sem invalidar nada
        conn.execute("""update public.psn_accounts set sony_tested_at = coalesce(last_check_at, updated_at, created_at)
                        where status = 'linked' and sony_tested_at is null""")
        assert conn.execute('select sony_tested_at from psn_accounts where id=%s', (acc['id'],)).fetchone()['sony_tested_at'] is not None


def test_teste_do_login_preenche_e_novo_login_zera(world, monkeypatch):
    api, user = _owner('dono_testado')
    cid = str(_create_existing_ps4_console(user['id'], 'TST-01', 'PS4 testado')['id'])
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-testada'}).json()
    creds = {'access_token': 'AT', 'refresh_token': 'RT', 'expires_at': 99}
    prof = {'account_id': 'QUJD', 'online_id': 'dono_psn'}
    monkeypatch.setattr(psn_oauth, 'login', lambda url: (creds, prof))
    monkeypatch.setattr(psn_oauth, 'refresh', lambda rt: (creds, prof))
    api.post(f"/owner/psn-accounts/{acc['id']}/login/start")
    assert api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': f'{psn_oauth.REDIRECT}?code=a'}).status_code == 200
    st = _tested(acc['id'])
    assert st['s'] == 'linked' and st['t'] is None                       # logou, ainda não testou
    assert api.get('/owner/psn-accounts').json()[0]['sony_tested'] is False
    # rascunho nunca barrado: tarifa salva mesmo sem teste
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100}).status_code == 200
    assert 'Teste o login Sony' in ' '.join(api.get(f'/owner/consoles/{cid}/review').json()['missing'])
    assert api.get(f'/owner/consoles/{cid}/review').json()['step2']['sony_tested'] is False
    assert api.post(f"/owner/psn-accounts/{acc['id']}/test").json()['ok'] is True
    assert _tested(acc['id'])['t'] is not None
    assert api.get(f'/owner/consoles/{cid}/review').json()['step2']['sony_tested'] is True
    api.post(f"/owner/psn-accounts/{acc['id']}/login/start")
    api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': f'{psn_oauth.REDIRECT}?code=b'})
    assert _tested(acc['id'])['t'] is None                              # novo login exige novo teste


def test_teste_que_falha_nao_aceita_o_vinculo(world, monkeypatch):
    api, user = _owner('dono_falha')
    acc = api.post('/owner/psn-accounts', json={'label': 'conta-falha'}).json()
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked', credentials_enc=%s where id=%s",
                     (security.encrypt('{"refresh_token": "RT"}'), acc['id']))
    def expired(rt):
        raise AppError(401, 'psn_token_expired', 'Login Sony expirado.')
    monkeypatch.setattr(psn_oauth, 'refresh', expired)
    assert api.post(f"/owner/psn-accounts/{acc['id']}/test").json()['ok'] is False
    st = _tested(acc['id'])
    assert st['t'] is None and st['s'] == 'expired'


def test_playstation_app_exige_teste_no_backend(world):
    with tx() as conn:
        untested = insert(conn, 'psn_accounts', {'label': 'sem-teste', 'status': 'linked', 'agent_id': world['agent']['id']})
        tested = insert(conn, 'psn_accounts', {'label': 'com-teste', 'status': 'linked', 'agent_id': world['agent']['id']})
        conn.execute('update psn_accounts set sony_tested_at=now() where id=%s', (tested['id'],))
        with pytest.raises(AppError) as e:
            psapp_flow.require_sony_tested(conn, untested['id'])
        assert e.value.code == 'sony_not_tested'
        psapp_flow.require_sony_tested(conn, tested['id'])
