"""Card 511: excluir o console com o encerramento pendente não pode prender o aparelho para sempre."""
from app.core.db import insert, one, tx
from app.gamebridge import get_adapter
from app.gamebridge.contract import AdapterError, AdapterResult
from app.services import account_deletion, operational_leases
from test_card504_pix_reconhecimento import _tested_console


def _excluir_com_encerramento_pendente(world, freeze, monkeypatch, name):
    api, _, _, cid = _tested_console(world, freeze, name)
    adapter = get_adapter('remote_play_native')

    def agente_nao_responde(ref, **_):
        raise AdapterError('agent_error', 'tempo esgotado')

    monkeypatch.setattr(adapter, 'disconnect', agente_nao_responde)
    with tx() as conn:
        console = one(conn, 'select physical_device_id, owner_user_id from consoles where id=%s', (cid,))
        lease = one(conn, '''insert into operational_leases(console_id,agent_id,owner_user_id,binding,resources,expires_at)
            values (%s,gen_random_uuid(),%s,%s,%s,clock_timestamp()-interval '1 second') returning generation''',
            (cid, console['owner_user_id'], 'a' * 64, ['physical:' + str(console['physical_device_id'])]))
        insert(conn, 'operational_lease_resources', {'resource': 'physical:' + str(console['physical_device_id']),
                                                     'generation': lease['generation']})
    assert api.delete(f'/owner/consoles/{cid}').status_code == 200

    return adapter, cid, str(console['owner_user_id'])


def _metodo(cid):
    with tx() as conn:
        return one(conn, 'select method from console_connection_configs where console_id=%s', (cid,))['method']


def _impedimentos(owner):
    with tx() as conn:
        return [b['code'] for b in account_deletion.impediments(conn, owner)]


def test_concessao_de_console_excluido_continua_recuperavel(world, freeze, monkeypatch):
    adapter, cid, _ = _excluir_com_encerramento_pendente(world, freeze, monkeypatch, '511_concessao')

    asked = []
    monkeypatch.setattr(adapter, 'cleanup_idle_connection',
                        lambda ref: asked.append((ref.console_id, ref.method)) or AdapterResult(ok=True, simulated=False, message=''))
    operational_leases.recover_orphans(cid)
    assert asked == [(cid, 'remote_play_native')]


def test_recuperacao_libera_o_metodo_do_console_excluido(world, freeze, monkeypatch):
    adapter, cid, owner = _excluir_com_encerramento_pendente(world, freeze, monkeypatch, '511_libera')
    # Enquanto a concessão está aberta quem barra a exclusão da conta é a própria concessão.
    assert 'leases' in _impedimentos(owner) and 'console_integrations' not in _impedimentos(owner)

    def recupera(ref):
        with tx() as conn:
            lease = one(conn, 'select * from operational_leases where console_id=%s and released_at is null', (ref.console_id,))
        assert operational_leases.release(operational_leases._envelope(lease), confirmed=True)
        return AdapterResult(ok=True, simulated=False, message='')

    monkeypatch.setattr(adapter, 'cleanup_idle_connection', recupera)
    assert operational_leases.recover_orphans(cid)
    assert _metodo(cid) == 'unconfigured'
    assert not {'leases', 'console_integrations'} & set(_impedimentos(owner))


def test_console_ja_excluido_nao_prende_a_exclusao_da_conta(world, freeze, monkeypatch):
    """Linhas que ficaram com método (concessão liberada antes desta correção) não podem travar o dono."""
    _, cid, owner = _excluir_com_encerramento_pendente(world, freeze, monkeypatch, '511_antigo')
    with tx() as conn:
        conn.execute('delete from operational_lease_resources where generation in '
                     '(select generation from operational_leases where console_id=%s)', (cid,))
        conn.execute('update operational_leases set released_at=clock_timestamp() where console_id=%s', (cid,))
    assert _metodo(cid) == 'remote_play_native'
    assert 'console_integrations' not in _impedimentos(owner)
