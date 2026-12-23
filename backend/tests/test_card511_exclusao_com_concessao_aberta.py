"""Card 511: excluir o console com o encerramento pendente não pode prender o aparelho para sempre."""
from app.core.db import insert, one, tx
from app.gamebridge import get_adapter
from app.gamebridge.contract import AdapterError, AdapterResult
from app.services import operational_leases
from test_card504_pix_reconhecimento import _tested_console


def test_concessao_de_console_excluido_continua_recuperavel(world, freeze, monkeypatch):
    api, _, _, cid = _tested_console(world, freeze, '511_concessao')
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

    asked = []
    monkeypatch.setattr(adapter, 'cleanup_idle_connection',
                        lambda ref: asked.append((ref.console_id, ref.method)) or AdapterResult(ok=True, simulated=False, message=''))
    operational_leases.recover_orphans(cid)
    assert asked == [(cid, 'remote_play_native')]
