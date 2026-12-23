import pytest

from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import connection_config
from test_card504_pix_reconhecimento import _tested_console


def test_console_ocupado_avisa_sem_jargao_e_diz_quanto_esperar(world, freeze):
    _, _, _, cid = _tested_console(world, freeze, '511_ocupado')
    with tx() as conn:
        console = one(conn, 'select physical_device_id, owner_user_id from consoles where id=%s', (cid,))
        lease = one(conn, '''insert into operational_leases(console_id,agent_id,owner_user_id,binding,resources,expires_at)
            values (%s,gen_random_uuid(),%s,%s,%s,clock_timestamp()+interval '30 seconds') returning generation''',
            (cid, console['owner_user_id'], 'a' * 64, ['physical:' + str(console['physical_device_id'])]))
        insert(conn, 'operational_lease_resources', {'resource': 'physical:' + str(console['physical_device_id']),
                                                     'generation': lease['generation']})
    with pytest.raises(AppError) as error, tx() as conn:
        connection_config._ensure_idle(conn, cid)
    assert error.value.code == 'operation_busy'
    assert 'ainda está finalizando' in error.value.message and 'tente novamente' in error.value.message
    assert not any(word in error.value.message.lower() for word in ('limpeza', 'operação', 'concessão'))
    wait = error.value.extra['retry_after']
    assert 1 <= wait <= 30 and f'{wait} segundos' in error.value.message
