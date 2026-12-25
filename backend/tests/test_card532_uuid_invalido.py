"""Card 532 (SEC-03): UUID inválido na fila pública deve responder 422, sem 500."""
from uuid import uuid4

import pytest

from conftest import Api


@pytest.mark.parametrize('console_id', ['not-a-uuid', '123', '00000000-0000-0000-0000-000000000000x'])
def test_fila_publica_recusa_uuid_invalido(console_id):
    r = Api().get(f'/queues/console/{console_id}')
    assert r.status_code == 422, f'{r.status_code}: {r.text}'
    assert r.json() == {'detail': 'Verifique os dados enviados.', 'code': 'validation_error',
                        'fields': {'console_id': 'Valor inválido.'}}


def test_fila_publica_uuid_valido_inexistente_continua_404():
    r = Api().get(f'/queues/console/{uuid4()}')
    assert r.status_code == 404, f'{r.status_code}: {r.text}'
    assert r.json()['code'] == 'not_found'
